#!/usr/bin/env python3
"""Test-only bridge exposing live `lib/cadre/` functions to Bash regression suites.

Lives strictly under `tests/lib/` (never shipped in `lib/`). Replaces legacy
`source lib/common.sh` / `source lib/grade.sh` / `source lib/engine/*.sh` calls
so every black-box and fixture suite exercises the real Python 3 core.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))

from cadre.benchmark.anchors import scan_anchors
from cadre.benchmark.grade import (
    UNUSABLE_GRADE,
    anchor_scan,
    coverage_scan,
    judge_incoherent,
    quote_collisions,
    reviewed_commit_line,
    run_gauntlet,
)
from cadre.benchmark.grade_report import (
    cost_per_hit,
    frontload_grade_cost,
    grade_report_metrics,
)
from cadre.benchmark.keys import (
    key_is_clean,
    key_item_text,
    key_problems,
    key_two_sided,
    two_sided_line,
)
from cadre.benchmark.miner import mine_fixes, verify_pair, verify_test_cmd
from cadre.core.agent import (
    inspect_adapters,
    window_closed_until,
    window_record,
)
from cadre.core.classify import (
    classify_run,
    content_empty,
    env_blocked,
    extract_severity_lines,
    failure_kind,
    failure_phrase,
    has_verdict,
    provider_window_closed,
    quota_exhausted,
    rate_limited,
    review_findings,
    window_reset_epoch,
)
from cadre.core.errors import CadreError
from cadre.core.git_ops import changed_files, detect_language, secrets_preflight
from cadre.core.hashing import (
    adapter_sha,
    content_sha,
    harness_files,
    harness_sha,
    update_lock,
    check_lock,
)
from cadre.core.json_extract import extract_json_slice
from cadre.core.paths import CadreEnv, slug
from cadre.core.prompts import render_review_prompt
from cadre.core.records import meta_field, meta_num, read_events, record_event
from cadre.engine.claims import engine_write_findings


def _env() -> CadreEnv:
    return CadreEnv.from_env(os.environ, root=os.environ.get("CADRE_ROOT") or ROOT)


def _sh_assign(name: str, val: str) -> str:
    return f"{name}={shlex.quote(val)}"


def _parse_kv_fields(args: list[str]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for tok in args:
        if "=" not in tok:
            continue
        k, v = tok.split("=", 1)
        if k.endswith("#"):
            key = k[:-1]
            if v == "" or v == "null":
                fields[key] = None
            elif v.lstrip("-").isdigit():
                fields[key] = int(v)
            else:
                fields[key] = None
        else:
            fields[k] = v
    return fields


def _cmd_run_gauntlet(args: list[str]) -> int:
    import cadre.benchmark.grade as grade_mod

    spec = args[0]
    runs = int(args[1]) if len(args) > 1 and args[1] else 1
    rescore = (args[2] == "1") if len(args) > 2 else False
    only = args[3] if len(args) > 3 else ""
    table_selection = os.environ.get("CADRE_TEST_SELECTION") or "all-runs"
    table_freeze = os.environ.get("CADRE_TEST_FREEZE") == "1"
    judges = [j.strip() for j in os.environ.get("CADRE_JUDGE", "").split(",") if j.strip()]
    cadre_env = _env()

    patches = []
    if os.environ.get("CADRE_TEST_GRADE_ONE") == "1":
        def _bash_grade_one(_cenv, judge_spec, keyfile, review_path, out_path, *, env=None, sleep_fn=None):
            call_env = dict(os.environ)
            call_env["CADRE_JUDGE"] = judge_spec
            call_env["UNUSABLE"] = json.dumps(UNUSABLE_GRADE, separators=(",", ":"))
            subprocess.run(
                ["bash", "-c", 'grade_one "$1" "$2" "$3"', "_", str(keyfile), str(review_path), str(out_path)],
                env=call_env,
                check=False,
            )

        patches.append(mock.patch.object(grade_mod, "grade_one", side_effect=_bash_grade_one))

    stub_rp = Path(os.environ.get("CADRE_ROOT", str(ROOT))) / "lib" / "run-pass.sh"
    if stub_rp.is_file() and stub_rp.resolve() != (ROOT / "lib" / "run-pass.sh").resolve():
        def _bash_run_pass(_cenv, label, sha, nruns, reviewers, *, checkout, base="HEAD~1", env=None, sleep_fn=None):
            call_env = dict(os.environ)
            call_env["CADRE_CHECKOUT"] = str(checkout)
            call_env["CADRE_PASS_BASE"] = base
            proc = subprocess.run(
                [str(stub_rp), label, sha, str(nruns), *reviewers],
                env=call_env,
                check=False,
            )
            return proc.returncode

        patches.append(mock.patch.object(grade_mod, "run_pass", side_effect=_bash_run_pass))

    from contextlib import ExitStack

    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        return run_gauntlet(
            cadre_env,
            spec,
            runs,
            rescore=rescore,
            only=only,
            table_selection=table_selection,
            table_freeze=table_freeze,
            judges=judges,
            env=os.environ,
        )


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: py_bridge.py <fn> [args...]", file=sys.stderr)
        return 2
    fn = sys.argv[1]
    args = sys.argv[2:]

    try:
        if fn == "slug":
            print(slug(args[0] if args else ""))
            return 0
        if fn == "content_sha":
            print(content_sha(args))
            return 0
        if fn == "harness_sha":
            print(harness_sha(os.environ.get("CADRE_ROOT") or ROOT))
            return 0
        if fn == "harness_files":
            r = Path(os.environ.get("CADRE_ROOT") or ROOT).resolve()
            for p in harness_files(r):
                try:
                    print(p.resolve().relative_to(r).as_posix())
                except ValueError:
                    print(str(p))
            return 0
        if fn == "adapter_sha":
            print(adapter_sha(args[0], _env()))
            return 0
        if fn == "is_promptless":
            info = inspect_adapters(_env(), [args[0]]).get(args[0])
            return 0 if (info is not None and info.promptless) else 1
        if fn == "classify_run":
            ctx = args[2] if len(args) > 2 else "run"
            print(classify_run(args[0], int(args[1]), ctx))
            return 0
        if fn == "content_empty":
            return 0 if content_empty(args[0]) else 1
        if fn == "failure_kind":
            rc = int(args[1]) if len(args) > 1 and args[1] != "" else None
            print(failure_kind(args[0], rc))
            return 0
        if fn == "failure_phrase":
            rc = int(args[1]) if len(args) > 1 and args[1] != "" else None
            secs = int(args[2]) if len(args) > 2 and args[2] != "" else None
            timeout = int(os.environ.get("CADRE_TIMEOUT", "900") or "900")
            print(failure_phrase(args[0], rc, secs, timeout=timeout))
            return 0
        if fn == "quota_exhausted":
            return 0 if quota_exhausted(args[0]) else 1
        if fn == "rate_limited":
            return 0 if rate_limited(args[0]) else 1
        if fn == "env_blocked":
            return 0 if env_blocked(args[0]) else 1
        if fn == "provider_window_closed":
            return 0 if provider_window_closed(args[0]) else 1
        if fn == "window_reset_epoch":
            print(window_reset_epoch(args[0]))
            return 0
        if fn == "window_record":
            print(window_record(_env(), args[0], args[1]))
            return 0
        if fn == "window_closed_until":
            ts = window_closed_until(_env(), args[0])
            if ts is None:
                return 1
            print(ts)
            return 0
        if fn == "review_findings":
            print(review_findings(args[0]))
            return 0
        if fn == "has_verdict":
            return 0 if has_verdict(args[0]) else 1
        if fn == "extract_json_slice":
            raw = sys.stdin.read()
            sliced = extract_json_slice(raw)
            if not sliced:
                return 1
            print(sliced)
            return 0
        if fn == "detect_language":
            head = args[2] if len(args) > 2 else "HEAD"
            print(detect_language(args[0], args[1], head))
            return 0
        if fn == "changed_files":
            head = args[2] if len(args) > 2 else "HEAD"
            for p in changed_files(args[0], args[1], head):
                print(p)
            return 0
        if fn == "coverage_scan":
            changed = [line for line in args[1].splitlines() if line] if len(args) > 1 else []
            res = coverage_scan(Path(args[0]), changed)
            print(_sh_assign("COV_TOTAL", str(res.total)))
            print(_sh_assign("COV_COVERED", str(res.covered)))
            print(_sh_assign("COV_AMBIG", str(res.ambig)))
            print(_sh_assign("COV_UNCOVERED", str(res.uncovered)))
            print(_sh_assign("COV_UNCOVERED_LIST", res.uncovered_list))
            return 0
        if fn == "secrets_preflight":
            secrets_preflight(args[0])
            return 0
        if fn == "render_review_prompt":
            prerun = args[3] if len(args) > 3 and args[3] else None
            since = args[4] if len(args) > 4 else ""
            sys.stdout.write(
                render_review_prompt(args[0], args[1], args[2], prerun_file=prerun, since=since)
            )
            return 0
        if fn == "record_event":
            record_event(args[0], _parse_kv_fields(args[1:]))
            return 0
        if fn == "record_rows":
            log_path, ev_type, *cols = args
            for ev in read_events(log_path, event_type=ev_type):
                vals = ["" if ev.get(c) is None else str(ev.get(c)) for c in cols]
                print("\t".join(vals))
            return 0
        if fn == "meta_field":
            print(meta_field(args[0], args[1]))
            return 0
        if fn == "meta_num":
            v = meta_num(args[0], args[1])
            if v is not None:
                print(v)
            return 0
        if fn == "input_lock":
            action = args[0]
            cenv = _env()
            if action == "update":
                update_lock(cenv)
                print(f"Updated input lock: {cenv.lock_file}")
                return 0
            if action == "check":
                problems, count = check_lock(cenv)
                if problems:
                    for p in problems:
                        print(f"cadre: {p}", file=sys.stderr)
                    return 1
                print(f"Input lock matches ({count} files).")
                return 0
            return 2
        if fn == "key_is_clean":
            return 0 if key_is_clean(args[0]) else 1
        if fn == "key_problems":
            for p in key_problems(args[0]):
                print(p)
            return 0
        if fn == "cost_per_hit":
            tb = int(args[0]) if args[0] else 0
            hits = int(args[1]) if args[1] else 0
            have = args[2] == "1"
            empty = bool(args[3]) if len(args) > 3 else False
            print(cost_per_hit(tb, hits, have, empty))
            return 0
        if fn == "key_item_text":
            print(key_item_text(args[0], args[1]))
            return 0
        if fn == "key_two_sided":
            for p in key_two_sided(args[0], args[1], args[2], args[3]):
                print(p)
            return 0
        if fn == "two_sided_line":
            print(two_sided_line(_env(), args[0], args[1]))
            return 0
        if fn == "judge_incoherent":
            return 0 if judge_incoherent(Path(args[0]), Path(args[1])) else 1
        if fn == "quote_collisions":
            for item in sorted(quote_collisions(Path(args[0]))):
                print(item)
            return 0
        if fn == "grade_report_metrics":
            m = grade_report_metrics(args[0])
            print(_sh_assign("METRIC_RATE", m.rate))
            print(_sh_assign("METRIC_COST", m.cost))
            print(_sh_assign("METRIC_SPREAD", m.spread))
            print(_sh_assign("METRIC_SPREAD_UNAVAIL", "1" if m.spread_unavail else "0"))
            print(_sh_assign("METRIC_CAP", m.cap))
            print(_sh_assign("METRIC_ROUNDS", m.rounds))
            return 0
        if fn == "frontload_grade_cost":
            frontload_grade_cost(Path(args[0]))
            return 0
        if fn == "anchor_scan":
            rep = anchor_scan(Path(args[0]), Path(args[1]), args[2], args[3])
            print(_sh_assign("ANCHOR_CHECKED", str(rep.checked)))
            print(_sh_assign("ANCHOR_DRIFT", str(rep.drift)))
            print(_sh_assign("ANCHOR_UNRESOLVED", str(rep.unresolved)))
            print(_sh_assign("ANCHOR_DRIFT_LIST", rep.drift_list))
            print(_sh_assign("ANCHOR_UNRESOLVED_LIST", rep.unresolved_list))
            return 0
        if fn == "anchor_scan_patch":
            # Direct unit test of scan_anchors (replaces direct awk -f lib/anchor-scan.awk call).
            res = scan_anchors(
                Path(args[0]).read_text(encoding="utf-8", errors="replace"),
                path=os.environ["CADRE_ANCHOR_PATH"],
                basename=os.environ["CADRE_ANCHOR_BASENAME"],
                patch=os.environ["CADRE_ANCHOR_PATCH"],
                blockers=[],
                unique=int(args[1]),
                oldlen=int(args[2]),
                newlen=int(args[3]),
            )
            print(f"{res.checked}\t{res.drift}\t{res.unresolved}\t{res.anchors}\t{res.unresolved_anchors}")
            return 0
        if fn == "reviewed_commit_line":
            print(reviewed_commit_line(Path(args[0]), args[1], int(args[2]), args[3]))
            return 0
        if fn == "verify_pair":
            receipts = Path(os.environ.get("VERIFY_RECEIPTS", str(_env().home / "verification")))
            print(verify_pair(Path(args[0]), args[1], _env(), receipts, os.environ))
            return 0
        if fn == "verify_test_cmd":
            print(verify_test_cmd(Path(args[0]), os.environ))
            return 0
        if fn == "mine_fixes":
            limit = int(args[1]) if len(args) > 1 else 150
            verify = os.environ.get("CADRE_VERIFY_PAIRS") == "1"
            for row in mine_fixes(Path(args[0]), _env(), limit=limit, verify=verify, env=os.environ):
                print(row)
            return 0
        if fn == "engine_severity_lines":
            for ln, sev, txt in extract_severity_lines(args[0]):
                print(f"{ln}\t{sev}\t{txt}")
            return 0
        if fn == "engine_write_findings":
            out_dir, synth, skipped_raw, *specs = args
            sk_rows: list[tuple[str, str, str]] = []
            for line in skipped_raw.splitlines():
                if not line:
                    continue
                parts = line.split("\t", 2)
                sk_rows.append((parts[0], parts[1] if len(parts) > 1 else "", parts[2] if len(parts) > 2 else ""))
            engine_write_findings(out_dir, synth, sk_rows, specs)
            return 0
        if fn == "run_gauntlet":
            return _cmd_run_gauntlet(args)

        print(f"py_bridge: unknown function '{fn}'", file=sys.stderr)
        return 2
    except CadreError as exc:
        print(f"cadre: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
