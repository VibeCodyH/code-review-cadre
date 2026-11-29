"""Benchmark grading and gauntlet orchestration (refactored port of `lib/grade.sh`)."""

from __future__ import annotations

from dataclasses import dataclass
import fcntl
import json
import locale
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable, Mapping, Sequence

from ..core.agent import retry_wait
from ..core.classify import failure_kind, misconfigured_line, rate_limited, review_findings
from ..core.errors import UsageError
from ..core.git_ops import run_git
from ..core.hashing import check_lock, harness_sha, sha256_file
from ..core.json_extract import _iter_balanced_objects, extract_json_slice
from ..core.paths import CadreEnv, is_same_or_inside, slug
from ..core.records import read_events
from ..core.specs import spec_agent
from .anchors import compute_blockers, scan_anchors
from .grade_report import (
    ROUND_FLOOR,
    GauntletState,
    ReportMetrics,
    build_report_header,
    build_zero_graded_verdict,
    compute_slot_verdict,
    cost_per_hit,
    frontload_grade_cost,
    grade_report_metrics,
    hit_rate_cell,
    render_hit_rates_table,
    render_language_slice,
    render_verdict_footer,
    slot_band,
)
from .keys import key_is_clean, key_items, key_severity, two_sided_line
from .pass_runner import run_pass
from .passes import init_home, judge_call, need_judge
from .table_manifest import TableManifest, TableManifestError

__all__ = [
    "ROUND_FLOOR",
    "ReportMetrics",
    "anchor_scan",
    "cmd_grade",
    "cmd_run",
    "cost_per_hit",
    "coverage_scan",
    "frontload_grade_cost",
    "grade_one",
    "grade_report_metrics",
    "hit_rate_cell",
    "judge_incoherent",
    "leak_check",
    "need_runs",
    "quote_collisions",
    "regrade_ledger",
    "reviewed_commit_line",
    "run_gauntlet",
    "scan_run_evidence",
    "slot_band",
]

UNUSABLE_GRADE = {"unusable": True, "items": {}, "extras": []}

_LEAK_HEADING_RE = re.compile(r"^#+ *K[0-9]+\b")
_LEAK_STRIP_HASH_RE = re.compile(r"^#+ *")
_LEAK_STRIP_K_RE = re.compile(r"^K[0-9]+ *[-.:] *")
_LEAK_STRIP_SEV_RE = re.compile(r"^(?:BLOCKING|SHOULD-FIX|NIT) *[-.:] *", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


def need_runs(raw: str) -> int:
    """Validate positional `[runs]` count (matching `need_runs()` in `lib/common.sh`)."""
    if not raw or not raw.isdigit():
        raise UsageError(
            f"runs must be a whole number, got '{raw}'.\n"
            "     Usage is positional: cadre grade <agent-spec> [runs] [pass-label].\n"
            "     There is no --rescore flag -- 'cadre grade' always re-grades."
        )
    val = int(raw)
    if val <= 0:
        raise UsageError(f"runs must be at least 1, got '{raw}'")
    return val


def _extract_grade_json(raw: str) -> str | None:
    """Extract the LAST valid JSON object string containing `.items` (verbatim, matching `lib/grade.sh`)."""
    for candidate in reversed(_iter_balanced_objects(raw)):
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(obj, dict) and "items" in obj:
            return candidate

    sliced = extract_json_slice(raw)
    if sliced:
        try:
            obj = json.loads(sliced)
            if isinstance(obj, dict) and "items" in obj:
                return sliced
        except ValueError:
            pass
    return None


def grade_one(
    cadre_env: CadreEnv,
    judge_spec: str,
    keyfile: Path,
    review_path: Path,
    out_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Grade one review file against `keyfile` with retries on judge rate limits."""
    if not review_path.is_file() or review_path.stat().st_size == 0:
        out_path.write_text(
            json.dumps(UNUSABLE_GRADE, separators=(",", ":")) + "\n", encoding="utf-8"
        )
        return

    e = os.environ if env is None else env
    judge_md = (cadre_env.root / "lib" / "prompts" / "judge.md").read_text(
        encoding="utf-8", errors="replace"
    )
    key_text = keyfile.read_text(encoding="utf-8", errors="replace")
    rev_text = review_path.read_text(encoding="utf-8", errors="replace")
    prompt = (
        f"{judge_md}\n"
        "=============== ANSWER KEY ===============\n"
        f"{key_text}\n"
        "=============== REVIEW ===============\n"
        f"{rev_text}"
    )

    retries_raw = e.get("CADRE_RETRIES", "3")
    max_retries = int(retries_raw) if retries_raw.isdigit() and int(retries_raw) > 0 else 3
    retry_base_raw = e.get("CADRE_RETRY_WAIT", "60")
    retry_base = int(retry_base_raw) if retry_base_raw.isdigit() else 60

    attempt = 1
    raw = ""
    tmp_probe = Path(f"{out_path}.tmp")
    while True:
        _rc, raw = judge_call(cadre_env, judge_spec, prompt, env=e)
        tmp_probe.write_text(raw, encoding="utf-8")
        is_rl = rate_limited(tmp_probe)
        tmp_probe.unlink(missing_ok=True)
        if not is_rl or attempt >= max_retries:
            break
        w = retry_wait(attempt, base=retry_base)
        print(
            f"    judge rate limited, waiting {w}s (attempt {attempt + 1}/{max_retries})",
            file=sys.stderr,
        )
        sleep_fn(w)
        attempt += 1

    parsed_raw = _extract_grade_json(raw)
    if parsed_raw is not None:
        out_path.write_text(parsed_raw + "\n", encoding="utf-8")
    else:
        Path(f"{out_path}.judge-raw").write_text(raw, encoding="utf-8")
        out_path.write_text(
            json.dumps(UNUSABLE_GRADE, separators=(",", ":")) + "\n", encoding="utf-8"
        )


def regrade_ledger(
    cadre_env: CadreEnv,
    grade_file: Path,
    new_grade_file: Path,
    judge_spec: str,
    keyfile: Path,
    kept_prior: bool,
) -> tuple[bool, int, str]:
    """Append one regrade audit line to `<grade>.regraded.jsonl`."""
    if not grade_file.is_file() or grade_file.stat().st_size == 0:
        return True, 0, ""

    def _load_obj(p: Path) -> Any:
        try:
            return json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return None

    def _items_of(obj: Any) -> dict[str, Any] | None:
        if not isinstance(obj, dict) or obj.get("unusable") is True:
            return None
        items = obj.get("items")
        return items if isinstance(items, dict) else {}

    prior_items = _items_of(_load_obj(grade_file))
    next_items = _items_of(_load_obj(new_grade_file))
    ksha = sha256_file(keyfile) if keyfile.is_file() else None
    hsha = harness_sha(cadre_env.root) or None

    changed: dict[str, dict[str, Any]] = {}
    if prior_items is not None and next_items is not None:
        for k in sorted(set(prior_items.keys()) | set(next_items.keys())):
            before = prior_items.get(k, "MISS")
            after = next_items.get(k, "MISS")
            if before != after:
                changed[k] = {"before": before, "after": after}

    entry = {
        "ts": int(time.time()),
        "judge": judge_spec,
        "key_sha256": ksha,
        "harness_sha": hsha,
        "prior_unusable": prior_items is None,
        "unusable": next_items is None,
        "kept_prior": kept_prior,
        "prior_items": prior_items,
        "items": next_items,
        "changed": changed,
    }
    ledger_path = Path(f"{grade_file}.regraded.jsonl")
    try:
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except OSError:
        return False, 0, ""

    summary = ", ".join(f"{k} {v['before']}→{v['after']}" for k, v in changed.items())
    return True, len(changed), summary


def leak_check(keyfile: Path, review_path: Path) -> int:
    """Count key item headings (>=25 chars) reproduced verbatim (case-insensitive) in `review_path`."""
    try:
        rev_low = review_path.read_bytes().decode("utf-8", errors="replace").lower()
    except OSError:
        return 0
    count = 0
    for line in keyfile.read_bytes().decode("utf-8", errors="replace").splitlines():
        if not _LEAK_HEADING_RE.search(line):
            continue
        txt = _LEAK_STRIP_HASH_RE.sub("", line)
        txt = _LEAK_STRIP_K_RE.sub("", txt)
        txt = _LEAK_STRIP_SEV_RE.sub("", txt)
        if len(txt) < 25:
            continue
        if txt.lower() in rev_low:
            count += 1
    return count


@dataclass
class RunEvidence:
    leaked: int = 0
    invalid_reason: str = ""
    invalid_error: str = ""
    failure_kind: str = ""
    delivery_kind: str = ""


def _parse_invalid_marker(path: Path) -> str | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("reason"), str):
        return None
    reason = _WS_RE.sub(" ", obj["reason"]).strip()
    if not reason or any(ord(ch) < 32 or ord(ch) == 127 for ch in reason):
        return None
    return reason


def scan_run_evidence(keyfile: Path, rf: Path, rec_rc: int | None) -> RunEvidence:
    """Inspect a run slot for key leaks, operator invalidation markers, and delivery failures."""
    ev = RunEvidence()
    artifact: Path | None = None
    for suffix in ("", ".failed", ".inconclusive", ".partial"):
        cand = Path(f"{rf}{suffix}")
        if (cand.is_file() and cand.stat().st_size > 0) or (suffix == ".failed" and cand.exists()):
            artifact = cand
            break
    if artifact is not None and artifact.is_file() and artifact.stat().st_size > 0:
        ev.leaked = leak_check(keyfile, artifact)
    if ev.leaked >= 2:
        return ev

    invalid_path = Path(f"{rf}.invalid.json")
    if invalid_path.exists():
        parsed_reason = _parse_invalid_marker(invalid_path)
        if parsed_reason is None:
            ev.invalid_error = (
                f"{rf.name}.invalid.json must contain one JSON object with a nonblank string reason; "
                "exclusion rejected"
            )
        else:
            ev.invalid_reason = parsed_reason
            return ev

    if not (rf.is_file() and rf.stat().st_size > 0) and Path(f"{rf}.failed").exists():
        ev.failure_kind = failure_kind(Path(f"{rf}.failed"), rec_rc)
        ev.delivery_kind = "" if rec_rc in (124, 137) else ev.failure_kind
    return ev


def judge_incoherent(grade_file: Path, review_path: Path) -> bool:
    """Return True if judge credited 0 items and 0 extras on a review with >=2 findings."""
    if not (
        grade_file.is_file()
        and grade_file.stat().st_size > 0
        and review_path.is_file()
        and review_path.stat().st_size > 0
    ):
        return False
    try:
        obj = json.loads(grade_file.read_text(encoding="utf-8", errors="replace"))
    except ValueError:
        return False
    if not isinstance(obj, dict):
        return False
    items = obj.get("items") or {}
    if isinstance(items, dict) and any(v in ("HIT", "DEFER") for v in items.values()):
        return False
    extras = obj.get("extras") or []
    if isinstance(extras, list) and len(extras) > 0:
        return False
    return review_findings(review_path) >= 2


def quote_collisions(grade_file: Path) -> set[str]:
    """Return key item IDs sharing a single normalized quote string inside one grade JSON."""
    if not grade_file.is_file() or grade_file.stat().st_size == 0:
        return set()
    try:
        obj = json.loads(grade_file.read_text(encoding="utf-8", errors="replace"))
    except ValueError:
        return set()
    if not isinstance(obj, dict):
        return set()
    items = obj.get("items") or {}
    quotes = obj.get("quotes") or {}
    if not isinstance(items, dict) or not isinstance(quotes, dict):
        return set()
    by_quote: dict[str, list[str]] = {}
    for k, v in items.items():
        if v not in ("HIT", "DEFER"):
            continue
        q_raw = quotes.get(k)
        if not isinstance(q_raw, str):
            continue
        q_norm = _WS_RE.sub(" ", q_raw).strip()
        if not q_norm or q_norm == "null":
            continue
        by_quote.setdefault(q_norm, []).append(k)
    collided: set[str] = set()
    for keys in by_quote.values():
        if len(keys) > 1:
            collided.update(keys)
    return collided


def _changed_files_triple_dot(repo: Path, base: str, sha: str) -> list[str]:
    if not base:
        return []
    proc = run_git(repo, ["diff", "--name-only", f"{base}...{sha}"])
    if proc.returncode != 0:
        return []
    return [line for line in proc.stdout.splitlines() if line]


@dataclass
class CoverageResult:
    total: int = 0
    covered: int = 0
    ambig: int = 0
    uncovered: int = 0
    uncovered_list: str = ""


def coverage_scan(review_path: Path, changed: Sequence[str]) -> CoverageResult:
    """Measure changed-file mention coverage without over-accusing."""
    res = CoverageResult()
    if not changed:
        return res
    try:
        body = review_path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        body = ""

    uncov: list[str] = []
    basenames = [f.rsplit("/", 1)[-1] for f in changed]
    for f, bn in zip(changed, basenames):
        if not f:
            continue
        res.total += 1
        if f in body:
            res.covered += 1
            continue
        pat = re.compile(rf"(?:^|[^A-Za-z0-9_/.-]){re.escape(bn)}(?:[^A-Za-z0-9]|$)", re.MULTILINE)
        if pat.search(body):
            if sum(1 for b in basenames if b == bn) >= 2:
                res.ambig += 1
            else:
                res.covered += 1
        else:
            res.uncovered += 1
            uncov.append(f)
    res.uncovered_list = ", ".join(uncov)
    return res


@dataclass
class AnchorReport:
    checked: int = 0
    drift: int = 0
    drift_list: str = ""
    unresolved: int = 0
    unresolved_list: str = ""


def anchor_scan(review_path: Path, repo: Path, base: str, sha: str) -> AnchorReport:
    """Advisory position-drift scan matching `anchor_scan()` in `lib/grade.sh`."""
    rep = AnchorReport()
    if not base or not review_path.is_file():
        return rep
    paths_proc = run_git(
        repo, ["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{base}...{sha}"]
    )
    if paths_proc.returncode != 0:
        return rep
    mb_proc = run_git(repo, ["merge-base", base, sha])
    if mb_proc.returncode != 0 or not mb_proc.stdout.strip():
        return rep
    oldtree = mb_proc.stdout.strip()
    old_ls = run_git(repo, ["-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", oldtree])
    new_ls = run_git(repo, ["-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", sha])
    if old_ls.returncode != 0 or new_ls.returncode != 0:
        return rep
    treepaths = sorted(set(old_ls.stdout.splitlines()) | set(new_ls.stdout.splitlines()))

    try:
        review_text = review_path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return rep

    drift_parts: list[str] = []
    unres_parts: list[str] = []
    for f in paths_proc.stdout.splitlines():
        if not f or "\\" in f or '"' in f or "\t" in f:
            continue
        bn = f.rsplit("/", 1)[-1]
        shares, blockers = compute_blockers(f, bn, treepaths)
        diff_proc = run_git(
            repo,
            [
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
                "--unified=3",
                f"{base}...{sha}",
                "--",
                f":(literal){f}",
            ],
        )
        if diff_proc.returncode != 0:
            continue
        patch_hunks = "\n".join(line for line in diff_proc.stdout.splitlines() if line.startswith("@@ "))
        old_cat = run_git(repo, ["cat-file", "-p", f"{oldtree}:{f}"], text=False)
        oldlen = len(old_cat.stdout.splitlines()) if (old_cat.returncode == 0 and old_cat.stdout) else 0
        new_cat = run_git(repo, ["cat-file", "-p", f"{sha}:{f}"], text=False)
        newlen = len(new_cat.stdout.splitlines()) if (new_cat.returncode == 0 and new_cat.stdout) else 0

        r = scan_anchors(
            review_text,
            path=f,
            basename=bn,
            patch=patch_hunks,
            blockers=blockers,
            unique=shares,
            oldlen=oldlen,
            newlen=newlen,
        )
        rep.checked += r.checked
        rep.drift += r.drift
        rep.unresolved += r.unresolved
        if r.anchors != "-":
            drift_parts.append(r.anchors)
        if r.unresolved_anchors != "-":
            unres_parts.append(r.unresolved_anchors)

    rep.drift_list = ", ".join(drift_parts)
    rep.unresolved_list = ", ".join(unres_parts)
    return rep


def reviewed_commit_line(runlog: Path, cand_slug: str, nruns: int, row_commit: str) -> str:
    """Compare recorded `target_sha` completions in `runs.jsonl` against the pass registry commit."""
    order: list[str] = []
    runs_by_commit: dict[str, list[int]] = {}
    for ev in read_events(runlog, event_type="complete"):
        if str(ev.get("slug") or "") != cand_slug:
            continue
        raw_r = ev.get("run")
        r_num = (
            raw_r
            if isinstance(raw_r, int)
            else (int(raw_r) if isinstance(raw_r, str) and raw_r.isdigit() else 0)
        )
        if not (1 <= r_num <= nruns):
            continue
        c = str(ev.get("target_sha") or "") or "-"
        if c not in runs_by_commit:
            order.append(c)
            runs_by_commit[c] = []
        if r_num not in runs_by_commit[c]:
            runs_by_commit[c].append(r_num)

    unrec = okruns = ""
    desc_parts: list[str] = []
    nrec = nbad = 0
    for c in order:
        rl = ",".join(str(x) for x in runs_by_commit[c])
        label = f"runs {rl}" if "," in rl else f"run {rl}"
        if c == "-":
            unrec = label
            continue
        nrec += 1
        if row_commit and c.startswith(row_commit):
            okruns = label
            desc_parts.append(f"`{c}` ({label}, the row's commit)")
        else:
            nbad += 1
            desc_parts.append(f"`{c}` ({label})")

    if nrec == 0:
        return (
            "Reviewed commit: not recorded (the run record predates the field, or this candidate has none), "
            f"so the anchor positions below cannot be shown to match the tree the reviewers saw. Pass row: `{row_commit[:12]}`."
        )
    if nbad == 0 and nrec == 1:
        if unrec:
            return (
                f"Reviewed commit: `{row_commit[:12]}` ({okruns}), matches the pass row. "
                f"No commit recorded for {unrec}, so that is unverifiable."
            )
        return f"Reviewed commit: `{row_commit[:12]}` on every run record, matches the pass row."

    kind = "MISMATCH" if nbad > 0 else "DISAGREES"
    line1 = f"Reviewed commit: ★ {kind}. The run record names {', '.join(desc_parts)}; the pass row now says `{row_commit}`."
    if nrec > 1:
        line1 += f" The run record disagrees with itself: {nrec} different commits."
    if unrec:
        line1 += f" No commit recorded for {unrec}, so that is unverifiable."
    line2 = (
        "Anchor positions below are checked against the pass row's commit; "
        "for a run recorded at another commit they describe a tree its reviewer never saw."
    )
    return f"{line1}\n{line2}"


def _load_pass_rows(passes_file: Path) -> list[tuple[str, str, str, str, str]]:
    rows: list[tuple[str, str, str, str, str]] = []
    if not passes_file.is_file():
        return rows
    for raw_line in passes_file.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw_line.split("|", 4)
        label = parts[0].strip() if parts else ""
        if not label or label.startswith("#"):
            continue
        rows.append(
            (
                label,
                parts[1].strip() if len(parts) > 1 else "",
                parts[2].strip() if len(parts) > 2 else "",
                parts[3].strip() if len(parts) > 3 else "",
                parts[4].strip() if len(parts) > 4 else "",
            )
        )
    return rows


def _collect_pass_records(
    pass_record: Path, sl: str
) -> tuple[dict[int, int | None], dict[int, tuple[str, str, str]], str, bool]:
    complete_events = read_events(pass_record, event_type="complete")
    last_rc: dict[int, int | None] = {}
    last_meta: dict[int, tuple[str, str, str]] = {}
    for ev in complete_events:
        if str(ev.get("slug") or "") != sl:
            continue
        r_raw = ev.get("run")
        r_num = (
            r_raw
            if isinstance(r_raw, int)
            else (int(r_raw) if isinstance(r_raw, str) and r_raw.isdigit() else 0)
        )
        if r_num <= 0:
            continue
        rc_v = ev.get("rc")
        last_rc[r_num] = (
            rc_v
            if isinstance(rc_v, int) and not isinstance(rc_v, bool)
            else (int(rc_v) if isinstance(rc_v, str) and rc_v.isdigit() else None)
        )
        fr = str(ev.get("finish_reason") or "") or "-"
        ct = "" if ev.get("completion_tokens") is None else str(ev.get("completion_tokens"))
        oc = "" if ev.get("output_cap") is None else str(ev.get("output_cap"))
        last_meta[r_num] = (fr, ct or "-", oc or "-")

    pass_lang = ""
    pass_lang_field = False
    if complete_events:
        last_ev = complete_events[-1]
        if "language" in last_ev:
            pass_lang_field = True
            pass_lang = str(last_ev.get("language") or "")
    return last_rc, last_meta, pass_lang, pass_lang_field


def _preflight_pass_runs(
    cadre_env: CadreEnv,
    st: GauntletState,
    tm: TableManifest,
    label: str,
    sl: str,
    keyfile: Path,
    items: Sequence[str],
    runs: int,
    requested_runs: int,
    table_selection: str,
    last_rc: Mapping[int, int | None],
) -> tuple[dict[int, RunEvidence], int]:
    """Scan all run slots for leaks, operator-invalid markers, and delivery failures."""
    if table_selection == "first-run":
        for n in range(2, requested_runs + 1):
            tm.record_exclude("selection", label, n, "first-run selects numbered run 1 only")

    run_ev: dict[int, RunEvidence] = {}
    pass_invalid = 0
    for n in range(1, runs + 1):
        rf = cadre_env.home / label / f"{sl}-run{n}.md"
        rec_rc = last_rc.get(n)
        ev_n = scan_run_evidence(keyfile, rf, rec_rc)
        run_ev[n] = ev_n

        if ev_n.leaked >= 2:
            tm.record_run(label, n, "suspect", "")
            tm.record_exclude(
                "suspect", label, n, "Suspected answer-key leak; invalidates the whole table"
            )
            st.suspect += 1
            st.suspect_notes.append(
                f"- {label} run {n}: SUSPECT, quotes {ev_n.leaked} key items verbatim; "
                "not scored, operator exclusion cannot override this."
            )
            continue

        if ev_n.invalid_reason:
            tm.record_run(label, n, "operator-invalid", "")
            tm.record_exclude("operator-invalid", label, n, ev_n.invalid_reason)
            st.operator_invalid += 1
            pass_invalid += 1
            st.invalid_notes.append(f"- {label} run {n}: {ev_n.invalid_reason}")
            continue

        table_run_status = "pending-grade"
        if not (rf.is_file() and rf.stat().st_size > 0):
            if Path(f"{rf}.failed").exists():
                table_run_status = "timed-out" if rec_rc in (124, 137) else (ev_n.failure_kind or "failed")
            elif Path(f"{rf}.inconclusive").is_file() and Path(f"{rf}.inconclusive").stat().st_size > 0:
                table_run_status = "inconclusive"
            elif Path(f"{rf}.partial").is_file() and Path(f"{rf}.partial").stat().st_size > 0:
                table_run_status = "partial"
            else:
                table_run_status = "missing"

        if table_run_status == "partial":
            st.cutoff_runs += 1
        elif table_run_status == "no-output":
            st.empty_runs += 1

        tm.record_run(label, n, table_run_status, "")
        if table_run_status not in ("pending-grade", "failed", "no-output"):
            tm.record_exclude(table_run_status, label, n, f"No items scored: {table_run_status}")
        if ev_n.invalid_error:
            st.invalid_errors.append(f"- {label} run {n}: {ev_n.invalid_error}")

        if ev_n.delivery_kind in ("no-output", "failed") and items:
            if ev_n.delivery_kind == "no-output":
                st.delivery_no_output += 1
            else:
                st.delivery_failed += 1
            for k in items:
                st.delivery_miss += 1
                if key_severity(keyfile, k) == "blocking":
                    st.delivery_blocking_miss += 1
    return run_ev, pass_invalid


def _format_unusable_run(st: GauntletState, sl: str, n: int, rf: Path, ev_n: RunEvidence) -> str:
    st.unusable += 1
    why = "no output"
    has_partial = Path(f"{rf}.partial").is_file() and Path(f"{rf}.partial").stat().st_size > 0
    has_inc = Path(f"{rf}.inconclusive").is_file() and Path(f"{rf}.inconclusive").stat().st_size > 0
    if has_partial:
        why = f"stopped early, partial review in {sl}-run{n}.md.partial, not scored"
    if has_inc:
        why = f"ran but returned no review, see {sl}-run{n}.md.inconclusive, not scored"
        if has_partial:
            why += f" (an earlier attempt stopped early, see {sl}-run{n}.md.partial)"
    if Path(f"{rf}.failed").exists():
        fk = ev_n.failure_kind
        if fk == "misconfigured":
            why = (
                "MISCONFIGURED on this box, the reviewer was never called: "
                f"{misconfigured_line(Path(f'{rf}.failed'))[:120]}"
            )
        elif fk == "no-output":
            why = f"the provider returned NOTHING (no content in {sl}-run{n}.md.failed)"
            st.no_output_runs += 1
        elif fk == "timed-out":
            why = (
                "TIMED OUT -- cadre's own clock killed it, not a verdict on the model; "
                f"raise CADRE_TIMEOUT and re-run (see {sl}-run{n}.md.failed)"
            )
        else:
            why = f"the run produced output but no usable review, see {sl}-run{n}.md.failed"
        if has_partial:
            why += f" (an earlier attempt stopped early, see {sl}-run{n}.md.partial)"
    return f"- run {n}: **UNUSABLE** ({why})"


def _grade_run_with_judges(
    cadre_env: CadreEnv,
    st: GauntletState,
    label: str,
    sl: str,
    n: int,
    keyfile: Path,
    rf: Path,
    judges: Sequence[str],
    rescore: bool,
    max_retries: int,
    e: Mapping[str, str],
    sleep_fn: Callable[[float], None],
) -> tuple[list[Path], list[Path], list[str], list[str]]:
    """Run/load every judge on one review file, updating regrade ledgers safely."""
    gfs: list[Path] = []
    all_gfs: list[Path] = []
    bad_parts: list[str] = []
    kept_judges: set[str] = set()
    unrecorded_judges: set[str] = set()
    regrade_notes: list[str] = []
    run_regraded = False

    for j in judges:
        js = slug(j)
        gf = cadre_env.home / label / f"{sl}-run{n}.by-{js}.grade.json"
        all_gfs.append(gf)

        if rescore or not (gf.is_file() and gf.stat().st_size > 0):
            gf_new = Path(f"{gf}.new")
            gf_new_raw = Path(f"{gf}.new.judge-raw")
            gf_new.unlink(missing_ok=True)
            gf_new_raw.unlink(missing_ok=True)
            grade_one(cadre_env, j, keyfile, rf, gf_new, env=e, sleep_fn=sleep_fn)
            if gf_new.is_file() and gf_new.stat().st_size > 0:
                prior_ok = False
                if gf.is_file() and gf.stat().st_size > 0:
                    try:
                        prior_ok = json.loads(gf.read_text(encoding="utf-8")).get("unusable", False) is False
                    except ValueError:
                        prior_ok = False
                next_ok = True
                try:
                    next_ok = json.loads(gf_new.read_text(encoding="utf-8")).get("unusable", False) is not True
                except ValueError:
                    next_ok = False

                if prior_ok and not next_ok:
                    ok_led, _, _ = regrade_ledger(cadre_env, gf, gf_new, j, keyfile, kept_prior=True)
                    if ok_led:
                        fail_raw_dest = Path(f"{gf}.regrade-failed.judge-raw")
                        if gf_new_raw.is_file() and gf_new_raw.stat().st_size > 0:
                            os.replace(gf_new_raw, fail_raw_dest)
                        else:
                            fail_raw_dest.unlink(missing_ok=True)
                        kept_judges.add(j)
                        gf_new.unlink(missing_ok=True)
                        gf_new_raw.unlink(missing_ok=True)
                    else:
                        os.replace(gf_new, Path(f"{gf}.unapplied.json"))
                        unapp_raw = Path(f"{gf}.unapplied.judge-raw")
                        if gf_new_raw.is_file() and gf_new_raw.stat().st_size > 0:
                            os.replace(gf_new_raw, unapp_raw)
                        else:
                            unapp_raw.unlink(missing_ok=True)
                        unrecorded_judges.add(j)
                else:
                    ok_led, n_chg, chg_str = regrade_ledger(
                        cadre_env, gf, gf_new, j, keyfile, kept_prior=False
                    )
                    if ok_led:
                        if n_chg > 0:
                            regrade_notes.append(f"- {j}: {chg_str} (ledger: {gf.name}.regraded.jsonl)")
                            st.regrade_changed_items += n_chg
                            run_regraded = True
                        os.replace(gf_new, gf)
                        Path(f"{gf}.regrade-failed.judge-raw").unlink(missing_ok=True)
                        Path(f"{gf}.unapplied.json").unlink(missing_ok=True)
                        Path(f"{gf}.unapplied.judge-raw").unlink(missing_ok=True)
                        raw_dest = Path(f"{gf}.judge-raw")
                        if gf_new_raw.is_file() and gf_new_raw.stat().st_size > 0:
                            os.replace(gf_new_raw, raw_dest)
                        else:
                            raw_dest.unlink(missing_ok=True)
                    else:
                        os.replace(gf_new, Path(f"{gf}.unapplied.json"))
                        unapp_raw = Path(f"{gf}.unapplied.judge-raw")
                        if gf_new_raw.is_file() and gf_new_raw.stat().st_size > 0:
                            os.replace(gf_new_raw, unapp_raw)
                        else:
                            unapp_raw.unlink(missing_ok=True)
                        unrecorded_judges.add(j)
            else:
                gf_new.unlink(missing_ok=True)
                gf_new_raw.unlink(missing_ok=True)

        if j in kept_judges:
            why3 = "empty, truncated, or an error"
            fail_raw = Path(f"{gf}.regrade-failed.judge-raw")
            if fail_raw.is_file() and fail_raw.stat().st_size > 0:
                if rate_limited(fail_raw):
                    why3 = (
                        f"★ RATE-LIMITED or OUT OF QUOTA after {max_retries} attempts, "
                        "a judge outage and NOT a fact about the candidate"
                    )
                else:
                    why3 = f"its reply did not parse, see {gf.name}.regrade-failed.judge-raw"
            bad_parts.append(
                f"{j}: the regrade returned {why3}; the PRIOR grade is kept on disk unscored "
                f"(see {gf.name}.regraded.jsonl), re-run cadre grade"
            )
        elif j in unrecorded_judges:
            bad_parts.append(
                f"{j}: could not append {gf.name}.regraded.jsonl, so the new grade was NOT applied "
                f"and the prior stands unscored; the new grade is kept at {gf.name}.unapplied.json"
            )
        else:
            is_unusable = True
            if gf.is_file() and gf.stat().st_size > 0:
                try:
                    is_unusable = json.loads(gf.read_text(encoding="utf-8")).get("unusable", False) is True
                except ValueError:
                    is_unusable = True
            if is_unusable:
                why2 = "empty, truncated, or an error, NOT a clean pass"
                raw_f = Path(f"{gf}.judge-raw")
                if raw_f.is_file() and raw_f.stat().st_size > 0:
                    if rate_limited(raw_f):
                        why2 = (
                            f"★ RATE-LIMITED or OUT OF QUOTA after {max_retries} attempts, "
                            "so this is a judge outage and NOT a fact about the candidate"
                        )
                    else:
                        why2 = f"its reply did not parse, see {gf.name}.judge-raw"
                bad_parts.append(f"{j}: {why2}")
            elif judge_incoherent(gf, rf):
                bad_parts.append(
                    f"{j}: credited no key item and listed no extras against a review stating "
                    f"{review_findings(rf)} findings, so it did not read this review"
                )
            else:
                gfs.append(gf)

    if kept_judges:
        st.regrade_kept_runs += 1
        st.grading_failed = True
    if run_regraded:
        st.regrade_changed_runs += 1

    return gfs, all_gfs, bad_parts, regrade_notes


def _score_graded_run(
    cadre_env: CadreEnv,
    st: GauntletState,
    tm: TableManifest,
    label: str,
    n: int,
    keyfile: Path,
    rf: Path,
    items: Sequence[str],
    pass_clean: bool,
    judges: Sequence[str],
    gfs: Sequence[Path],
    regrade_notes: Sequence[str],
    last_meta: Mapping[int, tuple[str, str, str]],
    rep_lines: list[str],
) -> tuple[int, int, int]:
    """Reconcile judge verdicts for one usable run, returning `(bhit, btotal, bunres)`."""
    st.usable_runs += 1
    st.run_passes.setdefault(n, []).append(label)

    run_finish, run_ctok, run_cap = last_meta.get(n, ("-", "-", "-"))
    if run_finish == "length":
        st.capped_scored += 1
        tok_part = f", {run_ctok} tokens" if run_ctok != "-" else ""
        cap_part = f" of a {run_cap} cap" if run_cap != "-" else ""
        rep_lines.append(
            f"- run {n}: ★ the adapter reports the OUTPUT CAP was hit "
            f"(finish_reason=length{tok_part}{cap_part}); scored, but silence past the cut is not clearance"
        )
    if run_cap == "-":
        st.cap_unrecorded = True
    elif run_cap not in st.caps_seen:
        st.caps_seen.append(run_cap)

    if not st.receipt_empty and not pass_clean:
        pfile = cadre_env.home / label / "prompt.txt"
        if pfile.is_file() and pfile.stat().st_size > 0:
            st.receipt_prompt_bytes += pfile.stat().st_size
            st.receipt_review_bytes += rf.stat().st_size
            st.receipt_have = True
        else:
            st.receipt_empty = True

    grade_objs = [json.loads(gf.read_text(encoding="utf-8", errors="replace")) for gf in gfs]
    collided: set[str] = set()
    for gf in gfs:
        collided.update(quote_collisions(gf))

    run_bh = run_bt = run_bu = 0
    row_terms: list[str] = []
    for k in items:
        sev = key_severity(keyfile, k)
        verdicts_k = [str((obj.get("items") or {}).get(k) or "MISS") for obj in grade_objs]
        v = verdicts_k[0] if len(set(verdicts_k)) == 1 else "UNRESOLVED"
        if k in collided:
            v = "UNRESOLVED"

        st.total_items += 1
        if v == "HIT":
            st.total_hit += 1
        elif v == "UNRESOLVED":
            st.total_unresolved += 1

        if sev == "blocking":
            st.blocking_total += 1
            run_bt += 1
            st.run_btotal[n] = st.run_btotal.get(n, 0) + 1
            if v == "HIT":
                st.blocking_hit += 1
                run_bh += 1
                st.run_bhit[n] = st.run_bhit.get(n, 0) + 1
            elif v == "UNRESOLVED":
                st.blocking_unresolved += 1
                run_bu += 1
                st.run_bunres[n] = st.run_bunres.get(n, 0) + 1
            elif v == "DEFER":
                has_dq = any(
                    isinstance((obj.get("quotes") or {}).get(k), str)
                    and _WS_RE.sub(" ", (obj.get("quotes") or {})[k]) not in ("", "null")
                    for obj in grade_objs
                )
                if has_dq:
                    st.defer_on_blocking += 1
                else:
                    st.unquoted_defer += 1

        row_terms.append(f"{k}={v}")

    row_str = (" " + " ".join(row_terms)) if row_terms else ""
    verdict_parts: list[str] = []
    ex_parts: list[str] = []
    for idx_j, obj in enumerate(grade_objs):
        verdict_parts.append(str(obj.get("verdict") or "none"))
        extras_list = obj.get("extras") or []
        if isinstance(extras_list, list) and extras_list:
            xx = "; ".join(str(x) for x in extras_list)
            if xx:
                ex_parts.append(xx)
                if pass_clean:
                    st.clean_fp += 1
                    st.clean_extras.append(f"- {label} run {n} ({judges[idx_j]}): {xx}")
                else:
                    st.extras_all.append(f"- {label} run {n} ({judges[idx_j]}): {xx}")

    ex_joined = "; ".join(ex_parts)
    ex_tail = f", extras: {ex_joined}" if ex_joined else ""
    rep_lines.append(f'- run {n}:{row_str}, verdict "{" | ".join(verdict_parts)}"{ex_tail}')
    if regrade_notes:
        rep_lines.append(
            "  - ★ REGRADED, item verdicts moved from the prior grade (prior values kept in the ledger, never overwritten):"
        )
        for rn in regrade_notes:
            rep_lines.append(f"    {rn}")

    tm.record_run(label, n, "clean-graded" if pass_clean else "graded", row_str, gfs)

    for k in items:
        verdicts_k = [str((obj.get("items") or {}).get(k) or "MISS") for obj in grade_objs]
        if k in collided:
            rep_lines.append(
                f"  - {k} **UNRESOLVED**, credited to a sentence that also credits another item, "
                "so one finding is being counted twice:"
            )
            for idx_j, obj in enumerate(grade_objs):
                quotes_d = obj.get("quotes") or {}
                cq_raw = quotes_d.get(k)
                if not isinstance(cq_raw, str):
                    continue
                cq = _WS_RE.sub(" ", cq_raw)
                if not cq or cq == "null":
                    continue
                shared = [
                    qk
                    for qk, qv in quotes_d.items()
                    if isinstance(qv, str) and _WS_RE.sub(" ", qv) == cq
                ]
                rep_lines.append(f'    - {judges[idx_j]}: shared by {", ".join(shared)} ↳ "{cq}"')
            st.split_notes.append(f"- {label} run {n} {k} (one sentence credited to more than one item)")
            continue

        if len(set(verdicts_k)) > 1:
            rep_lines.append(
                f"  - {k} **UNRESOLVED**, the judges read this item differently, so it scores nothing:"
            )
            for idx_j, obj in enumerate(grade_objs):
                jq_raw = (obj.get("quotes") or {}).get(k)
                jq2 = _WS_RE.sub(" ", jq_raw) if isinstance(jq_raw, str) else ""
                if jq2 and jq2 != "null":
                    rep_lines.append(f'    - {judges[idx_j]}: {verdicts_k[idx_j]} ↳ "{jq2}"')
                else:
                    rep_lines.append(f"    - {judges[idx_j]}: {verdicts_k[idx_j]} (no quote)")
            st.split_notes.append(f"- {label} run {n} {k} ({' vs '.join(verdicts_k)})")
            continue

        if verdicts_k[0] in ("HIT", "DEFER"):
            for idx_j, obj in enumerate(grade_objs):
                q_raw = (obj.get("quotes") or {}).get(k)
                q_norm = _WS_RE.sub(" ", q_raw) if isinstance(q_raw, str) else ""
                who = f" ({judges[idx_j]})" if len(grade_objs) > 1 else ""
                if q_norm and q_norm != "null":
                    rep_lines.append(f'  - {k}{who} ↳ "{q_norm}"')
                else:
                    rep_lines.append(
                        f"  - {k}{who} ⚠ credited with NO quote, so this grade cannot be re-checked"
                    )

    return run_bh, run_bt, run_bu


def _process_pass(
    cadre_env: CadreEnv,
    st: GauntletState,
    tm: TableManifest,
    spec: str,
    sl: str,
    runs: int,
    requested_runs: int,
    rescore: bool,
    only: str,
    table_selection: str,
    judges: Sequence[str],
    max_retries: int,
    pass_row: tuple[str, str, str, str, str],
    rep_lines: list[str],
    e: Mapping[str, str],
    sleep_fn: Callable[[float], None],
) -> None:
    """Run (if needed) and grade one registered pass, appending its report section."""
    label, sha, dir_s, base, key = pass_row
    keyfile = Path(key) if key.startswith("/") else (cadre_env.home / key)
    target = Path(dir_s) if dir_s.startswith("/") else (cadre_env.home / dir_s)
    pin_proc = run_git(target, ["rev-parse", "--verify", f"{sha}^{{commit}}"])
    pinned_sha = pin_proc.stdout.strip() if pin_proc.returncode == 0 else ""

    tm.record_pass(label, pinned_sha, keyfile)

    if only and only != label:
        tm.record_exclude("scope", label, None, f"Outside the requested pass scope: {only}")
        st.nfiltered += 1
        return

    if st.aborted:
        tm.record_exclude("not-attempted", label, None, f"The sweep aborted on {st.aborted}")
        st.skipped_lines.append(f"- {label}: NOT ATTEMPTED, the sweep aborted on '{st.aborted}'")
        st.nskipped += 1
        return

    if not keyfile.is_file():
        tm.record_exclude("missing-key", label, None, "Answer key is missing")
        print(f"  {label}: no key at {keyfile}, NOT GRADED")
        st.skipped_lines.append(f"- {label}: key missing at {keyfile}")
        st.nskipped += 1
        return

    if not target.is_dir():
        tm.record_exclude("missing-checkout", label, None, "Reviewed checkout is missing")
        print(f"  {label}: no checkout at {target}, NOT GRADED")
        st.skipped_lines.append(f"- {label}: checkout missing at {target}")
        st.nskipped += 1
        return

    if is_same_or_inside(keyfile, target):
        raise UsageError(
            f"{label}: the key is inside the reviewed checkout ({keyfile}). Move it out of {target}."
        )

    prc = 0
    if not rescore:
        print(f"==> {label}: running {spec}")
        prc = run_pass(
            cadre_env,
            label,
            sha,
            runs,
            [spec],
            checkout=target,
            base=base or "HEAD~1",
            env=e,
            sleep_fn=sleep_fn,
        )

    items = key_items(keyfile)
    pass_record = cadre_env.home / label / "runs.jsonl"
    last_rc, last_meta, pass_lang, pass_lang_field = _collect_pass_records(pass_record, sl)
    run_ev, pass_invalid = _preflight_pass_runs(
        cadre_env, st, tm, label, sl, keyfile, items, runs, requested_runs, table_selection, last_rc
    )

    if prc != 0:
        print(f"  {label}: run-pass.sh exited {prc}, ABORTING the sweep here")
        st.nskipped += 1
        st.aborted = label
        if prc == 6:
            st.skipped_lines.append(
                f"- {label}: NOT MEASURED, the provider's usage window closed (resume once it reopens)"
            )
            st.window_closed = True
        elif prc == 7:
            st.skipped_lines.append(
                f"- {label}: NOT MEASURED, every run came back empty (suspect a provider outage)"
            )
            st.provider_empty = True
        elif prc == 9:
            st.skipped_lines.append(
                f"- {label}: NOT MEASURED, the seat is MISCONFIGURED on this box "
                "(not installed, bad spec, or no adapter); the reviewer was never called"
            )
            st.measurement_failed = True
            st.misconfigured_seat = True
        else:
            st.skipped_lines.append(f"- {label}: no usable review, run-pass.sh exited {prc}")
            st.measurement_failed = True
        return

    print(f"==> {label}: grading")
    st.graded_passes += 1
    pass_usable = pass_reviews = passcov_runs = passcov_pctsum = 0
    pass_bhit = pass_btotal = pass_bunres = 0
    pass_changed = _changed_files_triple_dot(target, base, sha)
    if label.startswith("ref-"):
        st.reference_used = True

    pass_clean = key_is_clean(keyfile)
    if pass_clean:
        st.clean_passes += 1
        st.clean_labels.append(label)

    clean_suffix = " (CLEAN - false-positive probe, no planted defects)" if pass_clean else ""
    rep_lines.extend([f"## {label}{clean_suffix}", ""])
    if pass_lang:
        rep_lines.extend([f"Language: `{pass_lang}` (dominant, by changed files; observational)", ""])
    elif pass_lang_field:
        rep_lines.extend(["Language: none detected (no recognisable source file changed)", ""])
    else:
        rep_lines.extend(["Language: not recorded", ""])

    if not pass_clean:
        rep_lines.extend([two_sided_line(cadre_env, label, keyfile), ""])
    rep_lines.extend([reviewed_commit_line(pass_record, sl, runs, pinned_sha or sha), ""])

    for n in range(1, runs + 1):
        rf = cadre_env.home / label / f"{sl}-run{n}.md"
        ev_n = run_ev[n]
        if ev_n.leaked >= 2:
            if rf.is_file() and rf.stat().st_size > 0:
                pass_reviews += 1
            rep_lines.append(
                f"- run {n}: **★ SUSPECT, quotes {ev_n.leaked} key items verbatim**, this reviewer"
            )
            rep_lines.append("  probably read the answer key rather than finding the defects. NOT scored.")
            continue
        if ev_n.invalid_reason:
            rep_lines.append(
                f"- run {n}: **OPERATOR-INVALID**, excluded from both hit rates; see Operator-invalid runs."
            )
            continue
        if not (rf.is_file() and rf.stat().st_size > 0):
            rep_lines.append(_format_unusable_run(st, sl, n, rf, ev_n))
            continue

        pass_reviews += 1
        cov = coverage_scan(rf, pass_changed)
        cov_denom = cov.covered + cov.uncovered
        if cov.total == 0 or cov_denom == 0:
            c_why = (
                f"all {cov.ambig} changed file(s) ambiguous by shared basename"
                if cov.total > 0
                else "no changeset to measure against"
            )
            rep_lines.append(f"- run {n} coverage: — ({c_why})")
        else:
            amb_note = f" ({cov.ambig} ambiguous, shared basename)" if cov.ambig > 0 else ""
            rep_lines.append(f"- run {n} coverage: {cov.covered}/{cov_denom} changed files mentioned{amb_note}")
            if cov.uncovered > 0:
                rep_lines.append(f"  - never mentioned: {cov.uncovered_list}")
            passcov_runs += 1
            passcov_pctsum += (100 * cov.covered) // cov_denom

        anc = anchor_scan(rf, target, base, sha)
        if anc.checked > 0:
            rep_lines.append(
                f"- run {n} anchor positions: {anc.drift}/{anc.checked} outside diff hunks "
                f"(possible position drift; advisory); {anc.unresolved}/{anc.checked} past end of file "
                "(unresolved coordinate)"
            )
            if anc.drift > 0:
                rep_lines.append(f"  - outside hunks: {anc.drift_list}")
            if anc.unresolved > 0:
                rep_lines.append(f"  - past end of file: {anc.unresolved_list}")
        else:
            rep_lines.append(
                f"- run {n} anchor positions: — (no supported anchors with resolvable text hunks)"
            )

        gfs, all_gfs, bad_parts, regrade_notes = _grade_run_with_judges(
            cadre_env, st, label, sl, n, keyfile, rf, judges, rescore, max_retries, e, sleep_fn
        )
        if bad_parts:
            tm.record_run(label, n, "grading-failed", "", all_gfs)
            tm.record_exclude(
                "grading-failed", label, n, "One or more judges did not produce a usable grade"
            )
            st.unusable += 1
            rep_lines.append(f"- run {n}: **UNUSABLE** ({'; '.join(bad_parts)})")
            if gfs:
                rep_lines.append(
                    f"  The other judge's grade is on disk and was NOT discarded; "
                    f"`cadre run {spec} {runs}` re-grades only what is missing, or "
                    f"`cadre grade {spec} {runs}` re-grades every run."
                )
            continue

        pass_usable += 1
        rbh, rbt, rbu = _score_graded_run(
            cadre_env, st, tm, label, n, keyfile, rf, items, pass_clean, judges, gfs, regrade_notes, last_meta, rep_lines
        )
        pass_bhit += rbh
        pass_btotal += rbt
        pass_bunres += rbu

    if not pass_clean and passcov_runs > 0:
        pass_pct = passcov_pctsum // passcov_runs
        st.cov_npass += 1
        st.cov_pct_sum += pass_pct
        if pass_pct < st.cov_worst:
            st.cov_worst = pass_pct
            st.cov_worst_label = label
            st.cov_worst_frac = f"{pass_pct}%"

    if pass_usable == 0:
        rep_lines.append(
            "**No usable run on this pass, so it contributed no items to the graded-only score.**"
        )
        st.nskipped += 1
        st.graded_passes -= 1
        if pass_invalid == runs:
            st.skipped_lines.append(f"- {label}: every requested run was marked operator-invalid")
            st.measurement_failed = True
        elif pass_reviews > 0:
            print(f"  {label}: {pass_reviews} review(s) on disk, but NONE could be graded")
            rep_lines.append(
                "The review(s) themselves exist. This is a grading failure, and `cadre grade` re-runs it."
            )
            st.skipped_lines.append(
                f"- {label}: {pass_reviews} review(s) exist but none was gradeable (re-grade, do not re-review)"
            )
            st.grading_failed = True
        else:
            print(f"  {label}: every run was UNUSABLE, so this pass graded NOTHING")
            st.skipped_lines.append(f"- {label}: ran, but produced no usable review at all")
            st.measurement_failed = True
    else:
        st.lang_rows.append((pass_lang or "unknown", label, pass_bhit, pass_btotal, pass_bunres))
        if pass_btotal > 0 and (st.min_rounds is None or pass_usable < st.min_rounds):
            st.min_rounds = pass_usable

    rep_lines.append("")


def run_gauntlet(
    cadre_env: CadreEnv,
    spec: str,
    runs: int,
    *,
    rescore: bool,
    only: str = "",
    table_selection: str = "all-runs",
    table_freeze: bool = False,
    judges: Sequence[str],
    env: Mapping[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Execute or re-grade the full benchmark gauntlet for `spec`."""
    e = os.environ if env is None else env
    requested_runs = runs
    if table_selection == "first-run":
        runs = 1
    elif table_selection != "all-runs":
        raise UsageError(f"unknown table selection '{table_selection}'")

    sl = slug(spec)
    lock_path = cadre_env.home / f".gauntlet-{sl}.lock"
    cadre_env.home.mkdir(parents=True, exist_ok=True)
    lock_fh = lock_path.open("w", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise UsageError(
                f"another cadre run/grade of '{spec}' is already running (lock: {lock_path}).\n"
                "Two sweeps of one candidate share artifact paths and silently corrupt each\n"
                "other's runs, grades, and report. Wait for the other sweep, or kill it, then re-run."
            ) from exc

        jsl = slug(",".join(judges))
        scoped = bool(only)
        published_report = (
            cadre_env.home / f"report-{sl}-by-{jsl}-only-{slug(only)}.md"
            if scoped
            else cadre_env.home / f"report-{sl}-by-{jsl}.md"
        )

        try:
            tm = TableManifest(
                cadre_env,
                published_report,
                spec,
                requested_runs,
                table_selection,
                table_freeze,
                only,
                judges,
            )
        except TableManifestError as exc:
            print(f"cadre: {exc}", file=sys.stderr)
            return 1

        try:
            return _run_gauntlet_locked(
                cadre_env,
                tm,
                spec,
                sl,
                runs,
                requested_runs,
                rescore,
                only,
                scoped,
                table_selection,
                judges,
                e,
                sleep_fn,
            )
        except TableManifestError as exc:
            print(f"cadre: {exc}", file=sys.stderr)
            tm.abort()
            return 1
        except Exception:
            tm.abort()
            raise
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def _run_gauntlet_locked(
    cadre_env: CadreEnv,
    tm: TableManifest,
    spec: str,
    sl: str,
    runs: int,
    requested_runs: int,
    rescore: bool,
    only: str,
    scoped: bool,
    table_selection: str,
    judges: Sequence[str],
    e: Mapping[str, str],
    sleep_fn: Callable[[float], None],
) -> int:
    retries_raw = e.get("CADRE_RETRIES", "3")
    max_retries = int(retries_raw) if retries_raw.isdigit() and int(retries_raw) > 0 else 3

    st = GauntletState()
    rep_lines = build_report_header(spec, runs, only, scoped, judges)

    for pass_row in _load_pass_rows(cadre_env.home / "passes.conf"):
        _process_pass(
            cadre_env,
            st,
            tm,
            spec,
            sl,
            runs,
            requested_runs,
            rescore,
            only,
            table_selection,
            judges,
            max_retries,
            pass_row,
            rep_lines,
            e,
            sleep_fn,
        )

    tm.record_totals(
        st.blocking_hit,
        st.blocking_total,
        st.blocking_unresolved,
        st.total_hit,
        st.total_items,
        st.total_unresolved,
        st.delivery_blocking_miss,
        st.delivery_miss,
        st.suspect,
    )
    rep_lines.extend(render_hit_rates_table(st))

    report = tm.working_report
    if st.graded_passes <= 0:
        if st.nskipped > 0:
            head1, rc1, v_lines = build_zero_graded_verdict(st, spec, runs, rescore)
            rep_lines.extend(v_lines)
            report.write_text("\n".join(rep_lines) + "\n", encoding="utf-8")
            frontload_grade_cost(report)
            tm.finish(report)
            print()
            print(tm.published_report.read_text(encoding="utf-8", errors="replace"), end="")
            print()
            print(f"saved: {tm.published_report}")
            print(
                f"cadre: {head1} for '{spec}' -- {st.nskipped} pass(es) scored nothing",
                file=sys.stderr,
            )
            return rc1
        rep_lines.append("## Verdict: NOTHING MEASURED")
        report.write_text("\n".join(rep_lines) + "\n", encoding="utf-8")
        tm.finish(report)
        print("no passes graded. Check 'cadre passes'")
        return 1

    slot, reason = compute_slot_verdict(st, spec, only, scoped)
    rep_lines.extend(render_language_slice(st.lang_rows))
    rep_lines.extend(render_verdict_footer(st, spec, runs, rescore, scoped, judges, slot, reason))

    report.write_text("\n".join(rep_lines) + "\n", encoding="utf-8")
    frontload_grade_cost(report)
    tm.finish(report)

    print()
    print(tm.published_report.read_text(encoding="utf-8", errors="replace"), end="")
    print()
    print(f"saved: {tm.published_report}")

    if st.measurement_failed:
        print("cadre: some pass(es) produced no usable review. Exit 4, not a result.", file=sys.stderr)
        return 4
    if st.grading_failed:
        print(
            "cadre: pass(es) produced reviews that could NOT be graded. Exit 5: re-grade, do not re-review.",
            file=sys.stderr,
        )
        return 5
    if st.window_closed:
        print(
            "cadre: a provider usage window closed, so the sweep is INCOMPLETE. "
            "Exit 6: wait for the window to reopen, then re-run to resume.",
            file=sys.stderr,
        )
        return 6
    if st.invalid_errors:
        return 1
    return 0


def cmd_run(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre run <agent-spec> [runs] [pass-label]`."""
    if not argv or not argv[0]:
        raise UsageError("usage: cadre run <agent-spec> [runs] [pass-label]")
    spec = argv[0]
    runs_str = argv[1] if len(argv) >= 2 else "2"
    only = argv[2] if len(argv) >= 3 else ""

    if "?" in spec:
        raise UsageError("seat gates are for 'cadre review'; a graded pass needs every seat present")

    try:
        locale.setlocale(locale.LC_COLLATE, "")
    except locale.Error:
        pass
    try:
        lock_probs = check_lock(cadre_env)
    except (OSError, ValueError, KeyError) as exc:
        raise UsageError(f"input lock check failed before dispatch: {exc}") from exc
    if lock_probs:
        raise UsageError("input lock check failed before dispatch")

    e = os.environ if env is None else env
    init_home(cadre_env)
    _raw_j, jspecs = need_judge(cadre_env, env=e)
    runs = need_runs(runs_str)

    reg_labels = [row[0] for row in _load_pass_rows(cadre_env.home / "passes.conf")]
    if not reg_labels:
        raise UsageError("no passes registered, start with: cadre setup <repo-dir>")
    npasses = len(reg_labels)
    if only:
        if only not in reg_labels:
            raise UsageError(f"no pass named '{only}' (see: cadre passes)")
        npasses = 1

    print(f"judge(s): {' '.join(jspecs)}   candidate: {spec}")
    for j in jspecs:
        if spec_agent(spec) == spec_agent(j):
            print(f"⚠ the candidate and judge '{j}' are the same CLI, it will be grading itself.")
    print(f"up to {npasses * runs} review calls + {npasses * len(jspecs) * runs} judge calls.")
    print("(a ceiling, not a plan: outputs and grades that already exist are reused)")
    print()
    return run_gauntlet(cadre_env, spec, runs, rescore=False, only=only, judges=jspecs, env=e)


def cmd_grade(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre grade <agent-spec> [runs] [label] [--selection all-runs|first-run] [--freeze]`."""
    if not argv or not argv[0]:
        raise UsageError(
            "usage: cadre grade <agent-spec> [runs] [label] [--selection all-runs|first-run] [--freeze]"
        )
    spec = argv[0]
    rest = list(argv[1:])
    runs_str = "2"
    only = ""
    positional = 0
    table_selection = "all-runs"
    table_freeze = False

    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--selection":
            if i + 1 >= len(rest):
                raise UsageError("grade: --selection needs all-runs or first-run")
            table_selection = rest[i + 1]
            i += 2
            continue
        if arg == "--freeze":
            table_freeze = True
            i += 1
            continue
        if arg == "--rescore":
            need_runs(arg)
        if arg.startswith("--"):
            raise UsageError(f"grade: unknown option '{arg}'")
        if positional == 0:
            runs_str = arg
        elif positional == 1:
            only = arg
        else:
            raise UsageError("grade: too many positional arguments")
        positional += 1
        i += 1

    if table_selection not in ("all-runs", "first-run"):
        raise UsageError(
            f"grade: unknown selection '{table_selection}' (use all-runs or first-run)"
        )
    if "?" in spec:
        raise UsageError("seat gates are for 'cadre review'; a graded pass needs every seat present")

    runs = need_runs(runs_str)
    e = os.environ if env is None else env
    init_home(cadre_env)
    _raw_j, jspecs = need_judge(cadre_env, env=e)
    return run_gauntlet(
        cadre_env,
        spec,
        runs,
        rescore=True,
        only=only,
        table_selection=table_selection,
        table_freeze=table_freeze,
        judges=jspecs,
        env=e,
    )
