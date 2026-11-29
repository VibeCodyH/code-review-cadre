"""Blinded cross-examination rebuttal round (`--rebut`) and deterministic mark counting.

Matches the rebuttal round in `lib/run-review.sh` (lines 1050-1324, 1457-1492):
- Interleaves findings from every usable review without author names.
- Dispatches prompt-taking seats (sequential or parallel) via the caller's runner.
- Tallies votes deterministically (never by a model): `retracted`, `contested`,
  `survived`, `untested`, with conflicting repeat votes downgraded to `CONFLICT`.
- Writes `rebuttal.json` and renders the `## Rebuttal round` report section.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping, Sequence

from ..core.agent import AdapterInfo, capability_block
from ..core.classify import extract_severity_lines
from ..core.hashing import content_sha
from ..core.paths import CadreEnv, slug
from ..core.prompts import render_review_prompt
from ..core.records import read_events

_VERDICT_LINE_RE = re.compile(r"^[-*_#> `]*(overall +)?verdict", re.IGNORECASE)
_VOTE_ID_RE = re.compile(r"^[ >*_`#-]*f([0-9]+)", re.IGNORECASE)
_VOTE_SEP_RE = re.compile(r"^[*_` ]*[:.)-]+[ ]*[*_`]*[ ]*")
_REASON_LEAD_RE = re.compile(r"^[*_` ]*[-:]*[ ]*")


def rebut_votes(path: Path | str, n_findings: int) -> list[tuple[int, str, str]]:
    """Parse `(finding_id, vote, reason)` rows from one rebuttal artifact."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return []
    text = p.read_bytes().decode("utf-8", errors="replace")

    votes: dict[int, str] = {}
    reasons: dict[int, str] = {}
    order: list[int] = []

    for raw_line in text.splitlines():
        line = raw_line.replace("\t", " ").replace("\u2014", "-").replace("\u2013", "-")
        low = line.lower()
        m_id = _VOTE_ID_RE.match(low)
        if m_id is None:
            continue
        fid = int(m_id.group(1), 10)
        if fid < 1 or fid > n_findings:
            continue
        end = m_id.end()
        low = low[end:]
        line = line[end:]

        m_sep = _VOTE_SEP_RE.match(low)
        if m_sep is None:
            continue
        sep_end = m_sep.end()
        low = low[sep_end:]
        line = line[sep_end:]

        if low.startswith("holds"):
            v, k = "HOLDS", 5
        elif low.startswith("refuted"):
            v, k = "REFUTED", 7
        elif low.startswith("cannot tell"):
            v, k = "CANNOT TELL", 11
        else:
            continue

        reason = _REASON_LEAD_RE.sub("", line[k:])
        if len(reason) > 300:
            reason = reason[:300] + "..."

        if fid not in votes:
            votes[fid] = v
            reasons[fid] = reason
            order.append(fid)
        elif votes[fid] != v:
            votes[fid] = "CONFLICT"

    return [(fid, votes[fid], reasons[fid]) for fid in order]


def rebut_block(
    review_path: Path | str,
    line_no: int,
    boundary_lines: Sequence[int],
) -> list[str]:
    """Extract the finding prose block starting at 1-based `line_no` (up to 8 lines)."""
    nxt: int | None = None
    for b in boundary_lines:
        if b > line_no:
            nxt = b
            break
    end = line_no + 7
    if nxt is not None and (nxt - 1) < end:
        end = nxt - 1

    all_lines = Path(review_path).read_bytes().decode("utf-8", errors="replace").splitlines()
    slice_lines = all_lines[line_no - 1 : end]
    out: list[str] = []
    for idx, line in enumerate(slice_lines, start=1):
        if idx > 1 and _VERDICT_LINE_RE.match(line):
            break
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return out


@dataclass(frozen=True)
class RebuttalFinding:
    finding_id: int
    author: str
    file: str
    line: int
    severity: str
    source_text: str


@dataclass(frozen=True)
class RebuttalResult:
    ran: bool
    note: str = ""
    secs: int | None = None
    est_tokens: int = 0
    calls: int = 0
    findings_count: int = 0


def run_rebuttal_round(
    cadre_env: CadreEnv,
    out_dir: Path,
    *,
    mode: str,
    base: str,
    template_dir: Path,
    reviewers: Sequence[str],
    seat_states: Mapping[str, str],
    adapter_info: Mapping[str, AdapterInfo],
    jobs: int,
    runlog: Path,
    run_rebut_seat: Callable[[str, str, Path, str, int], tuple[str, str]],
) -> RebuttalResult:
    """Execute the `--rebut` cross-examination round and write `rebuttal.json`.

    `run_rebut_seat(spec, checkout_idx, rebut_prompt_path, rebut_prompt_sha, n_findings)`
    must run the seat in `kind="rebut"` mode and return `(state, console_log)`.
    """
    authors: list[str] = []
    author_file: dict[str, str] = {}
    for spec in reviewers:
        st = seat_states.get(spec, "failed")
        sl = slug(spec)
        if st == "ok":
            author_file[spec] = f"{sl}.md"
            authors.append(spec)
        elif st == "degraded":
            author_file[spec] = f"{sl}.md.partial"
            authors.append(spec)

    all_boundaries: dict[str, list[int]] = {}
    author_claims: dict[str, list[tuple[int, str, str]]] = {}
    for spec in authors:
        sev_lines = extract_severity_lines(out_dir / author_file[spec])
        all_boundaries[spec] = [ln for ln, _, _ in sev_lines]
        author_claims[spec] = [
            (ln, sev, txt) for ln, sev, txt in sev_lines if not _VERDICT_LINE_RE.match(txt)
        ]

    # Interleave findings one per author in turn so IDs don't reveal authorship.
    findings: list[RebuttalFinding] = []
    k = 0
    while True:
        added_any = False
        for spec in authors:
            claims = author_claims[spec]
            if k < len(claims):
                added_any = True
                ln, sev, txt = claims[k]
                findings.append(
                    RebuttalFinding(
                        finding_id=len(findings) + 1,
                        author=spec,
                        file=author_file[spec],
                        line=ln,
                        severity=sev,
                        source_text=txt.replace("\t", " "),
                    )
                )
        if not added_any:
            break
        k += 1

    not_asked: list[str] = []
    rb_seats: list[str] = []
    for spec in authors:
        info = adapter_info.get(spec)
        if info is not None and info.promptless:
            not_asked.append(f"{spec} (takes no prompt)")
            continue
        rb_seats.append(spec)

    note = ""
    if len(authors) < 2:
        note = f"skipped: {len(authors)} usable review(s), and a rebuttal needs at least two"
    elif not findings:
        note = "skipped: no review raised a finding, so there was nothing to rebut"
    elif not rb_seats:
        note = "skipped: no usable seat takes a prompt, so none could be asked"

    rebut_prompt_path = out_dir / "rebuttal-prompt.txt"
    rebut_prompt_sha = ""
    if not note:
        if mode == "diff":
            rb_scope = (
                f"The change under review is `git diff {base}...HEAD` in this checkout, "
                "and the findings are about that change."
            )
        else:
            rb_scope = "The code under review is this checkout as it stands."

        rendered = render_review_prompt(
            cadre_env.root / "lib" / "prompts" / "rebut.md",
            base,
            template_dir,
        )
        prompt_lines = [
            rb_scope if line == "{{SCOPE_LINE}}" else line for line in rendered.splitlines()
        ]
        prompt_lines.append("")
        prompt_lines.append(f"===== FINDINGS ({len(findings)}) =====")
        for fitem in findings:
            prompt_lines.append("")
            prompt_lines.append(f"F{fitem.finding_id}")
            blk = rebut_block(
                out_dir / fitem.file, fitem.line, all_boundaries[fitem.author]
            )
            for bline in blk:
                prompt_lines.append(f"    {bline}")
        rebut_prompt_path.write_text("\n".join(prompt_lines) + "\n", encoding="utf-8")
        rebut_prompt_sha = content_sha([rebut_prompt_path])

        asked: list[str] = []
        for spec in rb_seats:
            blk_cap = capability_block(
                spec, "reviewer", info=adapter_info.get(spec), prompt=rebut_prompt_path
            )
            if blk_cap is not None:
                decl, reason = blk_cap
                not_asked.append(f"{spec} (capability preflight, {decl}: {reason})")
                print(f"  {spec}: rebuttal SKIPPED by capability preflight ({decl}: {reason})")
                continue
            asked.append(spec)
        rb_seats = asked

    if not note and not rb_seats:
        note = "skipped: every seat that could answer was refused by its capability preflight"

    rebut_json_path = out_dir / "rebuttal.json"
    if note:
        print(f"rebuttal round {note}")
        rebut_json_path.write_text(
            json.dumps({"ran": False, "skipped": note}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return RebuttalResult(ran=False, note=note, findings_count=len(findings))

    print(
        f"rebuttal round: {len(findings)} finding(s) from {len(authors)} review(s), "
        f"put to {len(rb_seats)} seat(s)"
    )

    rebut_states: dict[str, str] = {}
    if jobs <= 1:
        for idx, spec in enumerate(rb_seats, start=1):
            print(f"  {spec}: rebuttal started")
            st, log_text = run_rebut_seat(
                spec, f"b{idx}", rebut_prompt_path, rebut_prompt_sha, len(findings)
            )
            rebut_states[spec] = st
            if log_text:
                sys.stdout.write(log_text)
    else:
        for spec in rb_seats:
            print(f"  {spec}: rebuttal started")
        results_by_spec: dict[str, tuple[str, str]] = {}
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = [
                (
                    spec,
                    pool.submit(
                        run_rebut_seat,
                        spec,
                        f"b{idx}",
                        rebut_prompt_path,
                        rebut_prompt_sha,
                        len(findings),
                    ),
                )
                for idx, spec in enumerate(rb_seats, start=1)
            ]
            for spec, fut in futs:
                results_by_spec[spec] = fut.result()
        for spec in rb_seats:
            st, log_text = results_by_spec[spec]
            rebut_states[spec] = st
            if log_text:
                sys.stdout.write(log_text)

    vote_map: dict[tuple[str, int], str] = {}
    why_map: dict[tuple[str, int], str] = {}
    rebutter_rows: list[dict[str, Any]] = []
    for spec in rb_seats:
        sl = f"{slug(spec)}.rebut"
        st = rebut_states.get(spec, "failed")
        art: Path | None = None
        if st == "ok":
            art = out_dir / f"{sl}.md"
        elif st == "degraded":
            art = out_dir / f"{sl}.md.partial"
        n_ans = 0
        if art is not None:
            for fid, v, why in rebut_votes(art, len(findings)):
                vote_map[(spec, fid)] = v
                why_map[(spec, fid)] = why
                if v != "CONFLICT":
                    n_ans += 1
        rebutter_rows.append({"reviewer": spec, "state": st, "answered": n_ans})

    calls = 0
    rebut_secs: int | None = None
    rebut_est = 0
    for ev in read_events(runlog, event_type="rebut_complete"):
        calls += 1
        ev_secs = ev.get("secs")
        if isinstance(ev_secs, int):
            rebut_secs = (rebut_secs or 0) + ev_secs
        ev_pb = ev.get("prompt_bytes") if isinstance(ev.get("prompt_bytes"), int) else 0
        ev_b = ev.get("bytes") if isinstance(ev.get("bytes"), int) else 0
        rebut_est += (ev_pb + ev_b) // 4

    marks_rows: list[dict[str, Any]] = []
    for fitem in findings:
        held: list[str] = []
        refuted: list[str] = []
        unsure: list[str] = []
        novote: list[str] = []
        conflict: list[str] = []
        avote: str | None = None
        votes_list: list[dict[str, str]] = []

        for spec in rb_seats:
            v = vote_map.get((spec, fitem.finding_id), "")
            if v in ("HOLDS", "REFUTED", "CANNOT TELL"):
                votes_list.append(
                    {
                        "reviewer": spec,
                        "vote": v,
                        "reason": why_map.get((spec, fitem.finding_id), ""),
                    }
                )
            if spec == fitem.author:
                if v in ("HOLDS", "REFUTED", "CANNOT TELL"):
                    avote = v
                continue
            if v == "HOLDS":
                held.append(spec)
            elif v == "REFUTED":
                refuted.append(spec)
            elif v == "CANNOT TELL":
                unsure.append(spec)
            elif v == "CONFLICT":
                conflict.append(spec)
                novote.append(spec)
            else:
                novote.append(spec)

        if avote == "REFUTED":
            mark = "contested" if held else "retracted"
        elif refuted:
            mark = "contested"
        elif held:
            mark = "survived"
        else:
            mark = "untested"

        marks_rows.append(
            {
                "id": fitem.finding_id,
                "reviewer": fitem.author,
                "source": {"file": fitem.file, "line": fitem.line},
                "severity_stated": fitem.severity if fitem.severity else None,
                "source_text": fitem.source_text,
                "mark": mark,
                "author_vote": avote,
                "held_by": held,
                "refuted_by": refuted,
                "cannot_tell": unsure,
                "no_vote": novote,
                "conflicting": conflict,
                "votes": votes_list,
            }
        )

    doc = {
        "ran": True,
        "findings": len(findings),
        "rebutters": rebutter_rows,
        "not_asked": not_asked,
        "marks": marks_rows,
    }
    try:
        rebut_json_path.write_text(
            json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    except OSError:
        print(
            f"cadre: ⚠ could not write {rebut_json_path}; the marks are in report.md only",
            file=sys.stderr,
        )

    return RebuttalResult(
        ran=True,
        secs=rebut_secs,
        est_tokens=rebut_est,
        calls=calls,
        findings_count=len(findings),
    )


def render_rebuttal_markdown(rebuttal_json_path: Path | str) -> str:
    """Render the `## Rebuttal round` report section from `rebuttal.json`."""
    p = Path(rebuttal_json_path)
    if not p.is_file() or p.stat().st_size == 0:
        return ""
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""

    def _names(items: Sequence[str]) -> str:
        if not items:
            return "-"
        return ", ".join(f"`{x}`" for x in items)

    def _state_line(rb: Mapping[str, Any]) -> str:
        rev = rb.get("reviewer", "")
        st = rb.get("state", "failed")
        ans = rb.get("answered", 0)
        if st == "ok":
            return f"`{rev}` ok, answered {ans}"
        if st == "degraded":
            return f"`{rev}` **DEGRADED**, answered {ans}; findings it did not reach have no vote"
        if st == "inconclusive":
            return f"`{rev}` **INCONCLUSIVE**, no answer lines; casts no votes"
        return f"`{rev}` **FAILED**; casts no votes"

    lines: list[str] = ["", "## Rebuttal round", ""]
    if not data.get("ran"):
        lines.append(f"Requested, but {data.get('skipped', '')}.")
        return "\n".join(lines) + "\n"

    marks = data.get("marks", [])
    n_findings = data.get("findings", len(marks))
    lines.append(
        f"Every seat that returned a review was shown all {n_findings} finding(s) without their authors "
        "and asked to mark each HOLDS, REFUTED or CANNOT TELL against the code. cadre counted the answers; "
        "no model weighed them. A finding another seat refuted is **contested** however many held it, "
        "and nothing breaks the tie. **Untested** means no other seat gave an answer that counts: "
        "neither confirmed nor cleared."
    )
    lines.append("")
    counts = {
        m: sum(1 for item in marks if item.get("mark") == m)
        for m in ("contested", "retracted", "untested", "survived")
    }
    lines.append(
        f"**{counts['contested']} contested, {counts['retracted']} retracted, "
        f"{counts['untested']} untested, {counts['survived']} survived.**"
    )
    lines.append("")
    rebutters = data.get("rebutters", [])
    lines.append("Rebutters: " + "; ".join(_state_line(rb) for rb in rebutters) + ".")
    not_asked = data.get("not_asked", [])
    if not_asked:
        lines.append("Not asked: " + "; ".join(str(x) for x in not_asked) + ".")
    lines.append(
        "Each seat's answers are in `<seat>.rebut.md`, and the brief they answered is `rebuttal-prompt.txt`."
    )

    for m_key, title, show_reasons in (
        ("contested", "Contested", True),
        ("retracted", "Retracted by their author", True),
        ("untested", "Untested", False),
        ("survived", "Survived", False),
    ):
        xs = [item for item in marks if item.get("mark") == m_key]
        if not xs:
            continue
        lines.append("")
        lines.append(f"### {title} ({len(xs)})")
        lines.append("")
        for item in xs:
            lines.append(
                f"- **F{item['id']}** raised by `{item['reviewer']}`: {item['source_text']}"
            )
            av = item.get("author_vote") or "-"
            summary = (
                f"  author: {av}"
                f" · held: {_names(item.get('held_by', []))}"
                f" · refuted: {_names(item.get('refuted_by', []))}"
                f" · cannot tell: {_names(item.get('cannot_tell', []))}"
                f" · no answer: {_names(item.get('no_vote', []))}"
            )
            conflicting = item.get("conflicting", [])
            if conflicting:
                summary += f" · answered twice, differently: {_names(conflicting)}"
            lines.append(summary)
            if show_reasons:
                for vote in item.get("votes", []):
                    lines.append(
                        f"  - `{vote['reviewer']}` {vote['vote']}: {vote['reason']}"
                    )

    return "\n".join(lines) + "\n"
