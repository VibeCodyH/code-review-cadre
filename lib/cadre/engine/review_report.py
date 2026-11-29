"""Manifest, `slots.tsv`, and `report.md` rendering for live panel reviews."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys
from typing import Mapping, Sequence

from ..core.classify import failure_kind, misconfigured_line
from ..core.git_ops import run_git
from ..core.paths import CadreEnv, cksum_crc, slug
from ..core.records import SLOTS_SCHEMA_V, read_events, record_event
from ..core.specs import lineage_summary, spec_family
from .rebut import RebuttalResult, render_rebuttal_markdown

_SAFE_Q_RE = re.compile(r"^[A-Za-z0-9_@%+=:,./-]+$")


def shell_quote_q(value: str) -> str:
    """Match Bash `printf '%q'` for manifest path fields."""
    if not value:
        return "''"
    if _SAFE_Q_RE.match(value):
        return value
    # Escape control chars, quotes, and spaces using ANSI-C quoting $'...'
    escaped: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            escaped.append("\\\\")
        elif ch == "'":
            escaped.append("\\'")
        elif ch == "\n":
            escaped.append("\\n")
        elif ch == "\r":
            escaped.append("\\r")
        elif ch == "\t":
            escaped.append("\\t")
        elif code < 32 or code == 127:
            escaped.append(f"\\x{code:02x}")
        else:
            escaped.append(ch)
    return "$'" + "".join(escaped) + "'"


def _nonempty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _read_head_lines(path: Path, n: int) -> list[str]:
    try:
        return path.read_bytes().decode("utf-8", errors="replace").splitlines()[:n]
    except OSError:
        return []


@dataclass(frozen=True)
class ManifestContext:
    mode: str
    repo: Path
    template_dir: Path
    out_dir: Path
    real_base: str
    real_snap: str
    real_since: str
    dirty: bool
    untracked_count: int
    base_tree: str
    since_tree: str
    reviewed_tree: str
    diff_sha: str
    reviewers: tuple[str, ...]
    rolls: Mapping[str, int]
    roster_layer: str
    roster_path: str
    change_lang: str
    prerun_file: Path | None
    prerun_rc: int | None
    prerun_cmd: str
    prompt_path: Path
    harness_sha: str
    cadre_root: Path
    target_src: str = ""
    target_nfiles: int = 0
    target_kb: int = 0


def write_manifest(ctx: ManifestContext) -> Path:
    """Write `manifest.txt` (and `files.txt` in target mode) into `ctx.out_dir`."""
    lines: list[str] = [
        f"mode:      {ctx.mode}",
        f"target:    {os.path.realpath(ctx.repo)}",
    ]
    if ctx.mode == "diff":
        lines.append(f"base:      {ctx.real_base}")
        dirty_tag = "  (working tree)" if ctx.dirty else ""
        lines.append(f"snapshot:  {ctx.real_snap}{dirty_tag}")
        if ctx.real_since:
            lines.append(f"since:     {ctx.real_since}")
        lines.append(f"untracked: {ctx.untracked_count} file(s) carried in")
    else:
        lines.append(
            f"source:    {ctx.target_src} ({ctx.target_nfiles} file(s), {ctx.target_kb}KB)"
        )
        files_txt = ctx.out_dir / "files.txt"
        lines.append(f"files:     {files_txt}")
        ls_proc = run_git(ctx.template_dir, ["ls-files"])
        if ls_proc.returncode == 0:
            files_txt.write_text(ls_proc.stdout, encoding="utf-8")
        else:
            print("cadre: ⚠ could not record the file list", file=sys.stderr)

    lines.append(f"base-tree: {ctx.base_tree}")
    if ctx.since_tree:
        lines.append(f"since-tree: {ctx.since_tree}")
    lines.append(f"reviewed-tree: {ctx.reviewed_tree or 'unknown'}")
    lines.append(f"diff-sha256: {ctx.diff_sha}")
    lines.append(f"roster:    {' '.join(ctx.reviewers)}")

    roll_parts = [
        f"{sp}={ctx.rolls[sp]}" for sp in ctx.reviewers if ctx.rolls.get(sp, 1) > 1
    ]
    if roll_parts:
        lines.append(f"rolls:     {' '.join(roll_parts)}")

    lines.append(f"roster-layer: {ctx.roster_layer or 'direct'}")
    lines.append(f"roster-path: {shell_quote_q(ctx.roster_path)}")
    lines.append(f"language:  {ctx.change_lang}")

    if ctx.prerun_file is not None:
        flat_cmd = ctx.prerun_cmd.replace("\n", " ")
        lines.append(f"prerun:    exit {ctx.prerun_rc} | {flat_cmd}")

    prompt_crc = cksum_crc(ctx.prompt_path.read_bytes())
    lines.append(f"prompt:    {prompt_crc}")
    lines.append(f"harness:   {ctx.harness_sha or 'unknown'}")

    rev_proc = run_git(ctx.cadre_root, ["rev-parse", "--short", "HEAD"])
    cadre_rev = rev_proc.stdout.strip() if rev_proc.returncode == 0 and rev_proc.stdout.strip() else "unknown"
    lines.append(f"cadre:     {cadre_rev}")

    mf = ctx.out_dir / "manifest.txt"
    mf.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return mf


@dataclass(frozen=True)
class SlotRow:
    panel: str
    seat: str
    family: str
    state: str
    bytes_count: int
    secs: int | None
    prompt_bytes: int | None
    v: int
    prompt_sha: str
    adapter_sha: str
    harness_sha: str
    model: str

    def to_tsv_line(self) -> str:
        secs_s = "" if self.secs is None else str(self.secs)
        pb_s = "" if self.prompt_bytes is None else str(self.prompt_bytes)
        return "\t".join(
            [
                self.panel,
                self.seat,
                self.family,
                self.state,
                str(self.bytes_count),
                secs_s,
                pb_s,
                str(self.v),
                self.prompt_sha,
                self.adapter_sha,
                self.harness_sha,
                self.model,
            ]
        )


def build_slot_rows(
    out_dir: Path,
    runlog: Path,
    reviewers: Sequence[str],
    skipped_rows: Sequence[tuple[str, str, str]],
    harness_sha: str,
) -> list[SlotRow]:
    """Assemble roster-driven 12-column slot rows from `runs.jsonl`."""
    panel_name = out_dir.name
    first_complete: dict[str, dict] = {}
    for ev in read_events(runlog, event_type="complete"):
        seat = ev.get("seat")
        if isinstance(seat, str) and seat not in first_complete:
            first_complete[seat] = ev

    def _make_row(spec: str, default_state: str, default_pb: int | None) -> SlotRow:
        ev = first_complete.get(spec)
        if ev is None:
            return SlotRow(
                panel=panel_name,
                seat=spec,
                family=spec_family(spec),
                state=default_state,
                bytes_count=0,
                secs=None,
                prompt_bytes=default_pb,
                v=SLOTS_SCHEMA_V,
                prompt_sha="",
                adapter_sha="",
                harness_sha=harness_sha,
                model="",
            )
        r_bytes = ev.get("bytes")
        r_secs = ev.get("secs")
        r_pb = ev.get("prompt_bytes")
        return SlotRow(
            panel=panel_name,
            seat=spec,
            family=str(ev.get("family") or spec_family(spec)),
            state=str(ev.get("state") or default_state),
            bytes_count=int(r_bytes) if isinstance(r_bytes, int) else 0,
            secs=int(r_secs) if isinstance(r_secs, int) else None,
            prompt_bytes=int(r_pb) if isinstance(r_pb, int) else default_pb,
            v=SLOTS_SCHEMA_V,
            prompt_sha=str(ev.get("prompt_sha") or ""),
            adapter_sha=str(ev.get("adapter_sha") or ""),
            harness_sha=str(ev.get("harness_sha") or harness_sha),
            model=str(ev.get("model") or ""),
        )

    rows: list[SlotRow] = []
    for spec in reviewers:
        rows.append(_make_row(spec, "failed", None))
    for sk_spec, _gate, _reason in skipped_rows:
        rows.append(_make_row(sk_spec, "skipped", 0))
    return rows


def write_slots_tsv(out_dir: Path, slot_rows: Sequence[SlotRow]) -> Path:
    """Write headerless `slots.tsv`."""
    dest = out_dir / "slots.tsv"
    text = "\n".join(r.to_tsv_line() for r in slot_rows) + "\n"
    dest.write_text(text, encoding="utf-8")
    return dest


@dataclass(frozen=True)
class ReportCounts:
    ok: int
    degraded: int
    inconclusive: int
    failed: int
    misconfigured: int


def write_report_md(
    ctx: ManifestContext,
    *,
    seat_states: Mapping[str, str],
    rolls_done_map: Mapping[str, tuple[int, int]],
    skipped_rows: Sequence[tuple[str, str, str]],
    gate_notice: str,
    rebut_enabled: bool,
    rebut_res: RebuttalResult | None,
    slot_rows: Sequence[SlotRow],
    runlog: Path,
    jobs: int,
    panel_t0: int,
    panel_t1: int,
    prerun_secs: int | None,
) -> tuple[Path, ReportCounts]:
    """Render `report.md` and record the `panel` timing event into `runlog`."""
    out = ctx.out_dir
    report_path = out / "report.md"
    parts: list[str] = []

    if ctx.mode == "diff":
        parts.append(f"# Review: {ctx.real_base[:9]}..{ctx.real_snap[:9]}\n")
    else:
        repo_name = Path(os.path.realpath(ctx.repo)).name
        parts.append(f"# Review: {repo_name} as it stands ({ctx.target_nfiles} file(s))\n")

    parts.append("\n")
    manifest_text = (out / "manifest.txt").read_text(encoding="utf-8", errors="replace")
    for line in manifest_text.splitlines():
        parts.append(f"    {line}\n")
    parts.append("\n## Reviewers\n\n")
    if gate_notice:
        parts.append(f"{gate_notice}.\n")

    ok_count = 0
    degraded_count = 0
    inconc_count = 0
    fail_count = 0
    misconf_count = 0

    for spec in ctx.reviewers:
        sl = slug(spec)
        st = seat_states.get(spec, "failed")
        rd = rolls_done_map.get(spec)
        r_note = f" x{rd[1]}" if rd is not None else ""
        r_done = f" ({rd[0]}/{rd[1]} rolls complete)" if rd is not None else ""

        if st == "ok":
            ok_count += 1
            parts.append(f"- `{spec}`{r_note} — ok{r_done}\n")
        elif st == "degraded":
            degraded_count += 1
            parts.append(
                f"- `{spec}`{r_note} — **DEGRADED**, stopped early{r_done}. Its findings are real; its\n"
                f"  silence is not. See `{sl}.md.partial`.\n"
            )
        elif st == "inconclusive":
            inconc_count += 1
            parts.append(
                f"- `{spec}` — **INCONCLUSIVE**. It ran and returned text, but the text\n"
                "  is not a review: no findings and no verdict. Not counted as a\n"
                f"  reviewer. See `{sl}.md.inconclusive`.\n"
            )
        else:
            fail_count += 1
            failed_file = out / f"{sl}.md.failed"
            if failure_kind(failed_file) == "misconfigured":
                misconf_count += 1
                mline = misconfigured_line(failed_file)[:160]
                parts.append(
                    f"- `{spec}` — **MISCONFIGURED**, never ran: {mline}. "
                    "A fault on this box, not a reviewer verdict.\n"
                )
            else:
                parts.append(
                    f"- `{spec}`{r_note} — **FAILED**{r_done}, see `{sl}.md.failed`\n"
                )

    for sk_spec, gate, reason in skipped_rows:
        if gate.startswith("?"):
            parts.append(f"- `{sk_spec}` — SKIPPED by its roster gate ({gate}: {reason}).\n")
        elif gate == "window":
            parts.append(
                f"- `{sk_spec}` — SKIPPED, {reason} (its last refusal stated the reset).\n"
            )
        elif gate == "dead":
            parts.append(
                f"- `{sk_spec}` — SKIPPED, {reason} "
                "(its adapter's liveness probe was told the model does not exist).\n"
            )
        else:
            parts.append(
                f"- `{sk_spec}` — SKIPPED by capability preflight ({gate}: {reason}).\n"
            )

    lin_n, lin_s, lin_dups = lineage_summary(ctx.reviewers)
    parts.append(f"\n{lin_n} independent lineage(s) across {lin_s} seat(s) dispatched.\n")
    if lin_dups:
        parts.append(
            "\n> **Correlated seats** — agreement between these is one perspective, not two:\n"
        )
        for fam, members in lin_dups:
            parts.append(f"> - {fam}: {', '.join(members)}\n")

    if misconf_count > 0:
        parts.append(
            f"\n> {misconf_count} requested seat(s) were **MISCONFIGURED** on this box and never ran.\n"
            "> The panel is smaller than the roster asked for. That is not a finding about\n"
            "> any reviewer; fix the roster or the install and re-run.\n"
        )

    if degraded_count > 0:
        parts.append(
            "\n> A **DEGRADED** reviewer ran out of tokens or time partway through. Read\n"
            "> what it found, but do not count the files it never mentioned as cleared,\n"
            "> and do not read it as disagreeing with anything it never reached.\n"
        )

    if inconc_count > 0:
        parts.append(
            "\n> An **INCONCLUSIVE** reviewer exited cleanly and produced text that is\n"
            "> not a review — a summary of the diff, a request for clarification, or\n"
            "> the diff echoed back. Length is not coverage: treat it as a reviewer\n"
            "> that did not run. It is excluded from the synthesis and clears nothing.\n"
        )

    if any(sp.startswith("coderabbit") for sp in ctx.reviewers):
        parts.append(
            "\n> `coderabbit` ignores the shared brief and applies its own review\n"
            "> contract, so its findings are not answering the same question as the\n"
            "> rest of this panel. Weigh agreement with it accordingly.\n"
        )

    if rebut_enabled and _nonempty(out / "rebuttal.json"):
        parts.append(render_rebuttal_markdown(out / "rebuttal.json"))

    for spec in ctx.reviewers:
        sl = slug(spec)
        parts.append(f"\n## {spec}\n\n")
        full_file = out / f"{sl}.md"
        partial_file = out / f"{sl}.md.partial"
        inconc_file = out / f"{sl}.md.inconclusive"
        failed_file = out / f"{sl}.md.failed"
        if _nonempty(full_file):
            parts.append(full_file.read_bytes().decode("utf-8", errors="replace"))
        elif _nonempty(partial_file):
            parts.append("_DEGRADED. Stopped early, so this covers only part of the diff._\n\n")
            parts.append(partial_file.read_bytes().decode("utf-8", errors="replace"))
        elif _nonempty(inconc_file):
            parts.append(
                "_INCONCLUSIVE. Ran, but returned no findings and no verdict. Not a review._\n\n"
            )
            for line in _read_head_lines(inconc_file, 20):
                parts.append(f"    {line}\n")
        elif failure_kind(failed_file) == "misconfigured":
            parts.append(
                "_MISCONFIGURED. The seat never ran; this is a fault on this box, not a review._\n\n"
            )
            for line in _read_head_lines(failed_file, 5):
                parts.append(f"    {line}\n")
        else:
            parts.append("_FAILED. Not a clean review._\n\n")
            for line in _read_head_lines(failed_file, 20):
                parts.append(f"    {line}\n")

    # Receipts table + panel wall-clock reconciliation.
    parts.append("\n## Receipts\n\n")
    parts.append("| seat | model | status | secs | prompt KB | review KB | est. tokens |\n")
    parts.append("|---|---|---|---|---|---|---|\n")

    total_secs = 0
    have_secs = False
    total_prompt = 0
    have_prompt = False
    total_review = 0
    total_est = 0
    panel_timed = 0
    panel_untimed = 0

    for row in slot_rows:
        prompt_kb = ""
        if row.prompt_bytes is not None:
            prompt_kb = f"{row.prompt_bytes / 1024:.1f}"
            total_prompt += row.prompt_bytes
            have_prompt = True
        review_kb = f"{row.bytes_count / 1024:.1f}"
        est_tokens = ((row.prompt_bytes or 0) + row.bytes_count) // 4
        total_est += est_tokens
        if row.secs is not None:
            total_secs += row.secs
            have_secs = True
            panel_timed += 1
        else:
            panel_untimed += 1
        total_review += row.bytes_count
        secs_str = "" if row.secs is None else str(row.secs)
        parts.append(
            f"| `{row.seat}` | {row.model} | {row.state} | {secs_str} | {prompt_kb} | {review_kb} | {est_tokens} |\n"
        )

    total_secs_display = str(total_secs) if have_secs else ""
    total_prompt_kb = f"{total_prompt / 1024:.1f}" if have_prompt else ""
    total_review_kb = f"{total_review / 1024:.1f}"
    parts.append(
        f"| **panel total** | | | {total_secs_display} | {total_prompt_kb} | {total_review_kb} | {total_est} |\n"
    )
    parts.append(
        "\n> Estimated as bytes/4 of what the harness sent and received. Hidden reasoning tokens are invisible from outside the CLI and are NOT in this number: a seat that thinks long and answers short costs more than its row shows. This is a relative-spend signal, not a bill.\n"
    )

    rebut_ran = bool(rebut_res is not None and rebut_res.ran)
    rebut_secs = rebut_res.secs if (rebut_res is not None and rebut_res.ran) else None
    if rebut_ran and rebut_res is not None:
        rsec_str = "-" if rebut_res.secs is None else str(rebut_res.secs)
        parts.append(
            f"\n> Rebuttal round: {rebut_res.calls} call(s), {rsec_str}s, ~{rebut_res.est_tokens} est. tokens. "
            "Not in the rows or the panel total above, and not in slots.tsv; each call is a `rebut_complete` event in runs.jsonl.\n"
        )

    panel_wall = panel_t1 - panel_t0
    panel_seat_secs = total_secs if have_secs else None
    panel_unattr = (
        panel_wall
        - (prerun_secs or 0)
        - (panel_seat_secs or 0)
        - (rebut_secs or 0)
    )

    panel_event: dict[str, object] = {
        "event": "panel",
        "panel": out.name,
        "jobs": jobs,
        "wall_secs": panel_wall,
        "prerun_secs": prerun_secs,
        "seat_secs": panel_seat_secs,
    }
    if rebut_ran:
        panel_event["rebut_secs"] = rebut_secs
    panel_event.update(
        {
            "timed_seats": panel_timed,
            "untimed_seats": panel_untimed,
            "unattributed_secs": panel_unattr,
            "est_tokens": total_est,
            "unattributed_tokens": None,
            "harness_sha": ctx.harness_sha,
            "ts": panel_t1,
        }
    )
    record_event(runlog, panel_event)

    panel_parts = f"{panel_seat_secs or 0}s in seats"
    if prerun_secs is not None:
        panel_parts += f", {prerun_secs}s in the pre-pass"
    if rebut_secs is not None:
        panel_parts += f", {rebut_secs}s in the rebuttal round"

    parts.append("\n")
    if panel_unattr < 0 and jobs <= 1:
        neg = abs(panel_unattr)
        parts.append(
            f"> ⚠ **The timers add up to more than the wall clock**: {panel_wall}s of wall time, {panel_parts}, "
            f"so **{neg}s are counted twice**. Seats ran one at a time, so their timers cannot overlap; "
            "the secs column above is suspect until this is found.\n"
        )
        print(
            f"cadre: ⚠ panel timers exceed its wall clock by {neg}s with --jobs 1; "
            "some second is counted twice (runs.jsonl, event panel)",
            file=sys.stderr,
        )
    elif jobs > 1:
        parts.append(
            f"> Wall clock: **{panel_wall}s** for this panel up to this table; {panel_parts}. "
            f"Seats ran up to {jobs} at a time, so their seconds overlap and do not lay end to end: "
            f"**unattributed {panel_unattr}s**, a net balance: overlap pulls it down, harness time and "
            "untimed seats push it up, so a negative figure means overlap outweighed the rest, not how much there was.\n"
        )
    else:
        parts.append(
            f"> Wall clock: **{panel_wall}s** for this panel up to this table; {panel_parts}. "
            f"**Unattributed: {panel_unattr}s**, harness time no timer covers (checkout copies, the prompt build, record writes).\n"
        )

    if panel_untimed > 0:
        parts.append(
            ">\n"
            f"> {panel_untimed} seat(s) were never timed; whatever they took is inside the unattributed figure, not in the secs column.\n"
        )
    parts.append(
        ">\n"
        "> Not timed: this table, the cleanup after it, and any synthesis that follows. "
        "Tokens have no measured panel total to reconcile against, so their residual is recorded as unmeasured.\n"
    )

    report_path.write_text("".join(parts), encoding="utf-8")
    return report_path, ReportCounts(
        ok=ok_count,
        degraded=degraded_count,
        inconclusive=inconc_count,
        failed=fail_count,
        misconfigured=misconf_count,
    )
