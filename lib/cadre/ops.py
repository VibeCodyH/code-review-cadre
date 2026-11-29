"""Shared operational and reporting commands (`passes`, `agents`, `lock`, `selfcheck`,
`preflight`, `onboard`, `receipts`, `seats`).

Seam invariant: imports ONLY `cadre.core`, never `cadre.engine` or `cadre.benchmark`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import locale
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Mapping, Sequence

from .core.agent import declaration_reason, inspect_adapters, seat_declarations
from .core.errors import UsageError
from .core.hashing import check_lock, lock_inventory, update_lock
from .core.paths import CadreEnv
from .core.records import read_events
from .core.specs import parse_roster, select_roster


def _set_user_collate_locale() -> None:
    try:
        locale.setlocale(locale.LC_COLLATE, "")
    except locale.Error:
        pass


def cmd_passes(cadre_env: CadreEnv, _argv: Sequence[str]) -> int:
    """List registered passes from `$CADRE_HOME/passes.conf`."""
    passes_file = cadre_env.home / "passes.conf"
    if not passes_file.is_file():
        print("no passes yet. Start with: cadre setup <repo-dir>")
        return 0
    print(f"{'LABEL':<18s} {'SHA':<10s} {'CHECKOUT':<24s} {'BASE':<10s} KEY")
    for raw in passes_file.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw.split("|", 4)
        label = parts[0] if parts else ""
        if not label or label.startswith("#"):
            continue
        sha = parts[1] if len(parts) > 1 else ""
        checkout = parts[2] if len(parts) > 2 else ""
        base = parts[3] if len(parts) > 3 else ""
        key = parts[4] if len(parts) > 4 else ""
        print(f"{label:<18s} {sha:<10s} {checkout:<24s} {base:<10s} {key}")
    return 0


def cmd_agents(
    cadre_env: CadreEnv,
    _argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Delegate `cadre agents` to `bin/agentcall --list`."""
    call_env = dict(os.environ if env is None else env)
    call_env["CADRE_ROOT"] = str(cadre_env.root)
    call_env["CADRE_HOME"] = str(cadre_env.home)
    call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)
    proc = subprocess.run(
        [str(cadre_env.root / "bin" / "agentcall"), "--list"],
        env=call_env,
        check=False,
    )
    return proc.returncode


def cmd_lock(cadre_env: CadreEnv, argv: Sequence[str]) -> int:
    """Run `cadre lock --update`."""
    if len(argv) != 1 or argv[0] != "--update":
        raise UsageError("usage: cadre lock --update")
    _set_user_collate_locale()
    try:
        update_lock(cadre_env)
    except (OSError, ValueError, KeyError) as exc:
        print(f"cadre: input lock: {exc}", file=sys.stderr)
        return 2
    print(f"Updated input lock: {cadre_env.lock_file}")
    return 0


def cmd_selfcheck(cadre_env: CadreEnv, argv: Sequence[str]) -> int:
    """Run `cadre selfcheck`."""
    if argv:
        raise UsageError("usage: cadre selfcheck")
    _set_user_collate_locale()
    try:
        files = lock_inventory(cadre_env)
        problems = check_lock(cadre_env)
    except (OSError, ValueError, KeyError) as exc:
        print(f"cadre: input lock: {exc}", file=sys.stderr)
        return 2
    if problems:
        for problem in problems:
            print(f"cadre: {problem}", file=sys.stderr)
        print(
            "Review the changes, then run cadre lock --update with the same environment.",
            file=sys.stderr,
        )
        return 1
    print(f"Input lock matches ({len(files)} files).")
    return 0


def cmd_preflight(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Show capability declarations (`cannot_*` / `model_cannot`) for the roster or all adapters."""
    roster_arg = ""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--roster":
            if i + 1 >= len(argv) or not argv[i + 1]:
                raise UsageError("--roster needs specs")
            roster_arg = argv[i + 1]
            i += 2
        elif arg in ("-h", "--help"):
            print("usage: cadre preflight [--roster a,b,c]")
            print("  Show each seat's capability declarations (what it cannot do).")
            return 0
        else:
            raise UsageError(f"preflight: unknown argument '{arg}' (try --roster a,b,c)")

    print(f"{'SEAT':<36s} CANNOT (undeclared = unrestricted)")
    print(f"{'------------------------------------':<36s} ----------------------------------------")
    print(
        f"{'model:cerebras/*':<36s} "
        "role:reviewer — cerebras rejects reasoning_content on the 2nd assistant turn after a tool call"
    )

    sel = select_roster(roster_arg or None, Path.cwd(), cadre_env, env=env)
    if sel is not None:
        entries = parse_roster(sel.raw, sel.source)
        path_suffix = f" ({sel.path})" if sel.path else ""
        print(f"Roster source: {sel.layer}{path_suffix}")
        specs = [entry.spec for entry in entries]
        inspected = inspect_adapters(cadre_env, specs, env=env)
        for spec in specs:
            decls = seat_declarations(spec, inspected.get(spec))
            if not decls:
                print(f"{spec:<36s} (none)")
            else:
                joined = "; ".join(f"{d} — {declaration_reason(spec, d)}" for d in decls)
                print(f"{spec:<36s} {joined}")
        return 0

    # No roster: list every shipped/user adapter sorted uniquely.
    names: set[str] = set()
    for directory in (cadre_env.root / "agents.d", cadre_env.agents_d):
        if not directory.is_dir():
            continue
        for script in directory.glob("*.sh"):
            if script.is_file():
                names.add(script.stem)
    sorted_names = sorted(names)
    inspected = inspect_adapters(cadre_env, sorted_names, env=env) if sorted_names else {}
    for name in sorted_names:
        decls = seat_declarations(name, inspected.get(name))
        if not decls:
            print(f"{name:<36s} (none)")
        else:
            joined = "; ".join(f"{d} — {declaration_reason(name, d)}" for d in decls)
            print(f"{name:<36s} {joined}")
    return 0


def cmd_onboard(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Print walkthrough or agent brief for adding a second free reviewer."""
    brief = False
    if argv:
        if argv[0] == "--brief":
            brief = True
        else:
            raise UsageError(f"onboard: unknown option '{argv[0]}' (only --brief)")

    e = os.environ if env is None else env
    doc = cadre_env.root / "docs" / "FREE-PANEL.md"
    inspected = inspect_adapters(cadre_env, env=e)
    installed = sorted(name for name, info in inspected.items() if info.installed)
    have = ",".join(installed)

    if brief:
        have_label = have or "none"
        print(
            f"""Copy everything below into your coding agent.
------------------------------------------------------------------------
I use a tool called cadre that runs several AI code reviewers on the same
diff. I have these reviewer CLIs installed: {have_label}. I want to add one
more from a DIFFERENT model family, for free, so the panel stops being one
opinion repeated.

Read {doc} and then do this for me:

1. Run `opencode models`. If it lists anything ending in `-free`, tell me
   the roster line to use and STOP; that route needs no key and no config.
2. Otherwise help me pick one free provider, and edit
   ~/.config/opencode/opencode.json to add its provider block. Merge into the
   existing file, do not overwrite it, and show me a diff before you write.
3. ★ For the API key, put the literal placeholder "{{env:PROVIDER_API_KEY}}"
   with the right variable name. Do NOT ask me for the key, do not read it
   from any file, and do not put a real key anywhere. Then tell me which of
   the three commands in "Where the key goes" to run myself.
4. Do NOT put the key in the repo's .env. Cadre's credential preflight refuses
   to run against a tree containing one, so that would break every review.
5. Finish by telling me the exact `cadre review --roster a,b` line to try.
------------------------------------------------------------------------"""
        )
        return 0

    path_str = e.get("PATH", "")
    oc_note = ""
    if not shutil.which("opencode", path=path_str):
        oc_note = (
            "\n    ⚠ opencode is not installed, and the two routes below need it. It is one\n"
            "      CLI that reaches many model families, which is why it is the cheapest\n"
            "      way to add a lineage: https://opencode.ai\n"
        )
    prefix = f"{installed[0]}," if installed else ""
    have_label = have or "nothing cadre recognises"
    print(
        f"""Adding a second reviewer, free.

You have installed: {have_label}
{oc_note}
Fastest route, no key and no config. If this lists anything ending in -free,
it is usable as a reviewer immediately:

    opencode models

    cadre review --roster {prefix}opencode:opencode/<the-free-one>

Next easiest, CodeRabbit. A real reviewer on a free tier, three reviews an
hour, nothing to configure once its CLI is installed and logged in:

    cadre review --roster {prefix}coderabbit

A keyed free tier, if you want a specific model family. opencode prompts for
the key with the input masked and stores it itself; cadre never sees it:

    opencode auth login -p cerebras
    opencode models cerebras
    cadre review --roster {prefix}opencode:cerebras/<model>

Full walkthrough, including the provider table, the three ways to supply a key
without it landing in an agent's transcript, and why the key must NOT go in
the repo's .env:

    {doc}

Or, to have your own coding agent do the config for you:

    cadre onboard --brief"""
    )
    return 0


@dataclass
class _ReceiptBucket:
    family: str
    schema: str
    model: str
    runs: set[tuple[str, str]] = field(default_factory=set)
    seats: int = 0
    ok: int = 0
    degraded: int = 0
    inconclusive: int = 0
    failed: int = 0
    skipped: int = 0
    secs: int = 0
    have_secs: bool = False
    prompt_bytes: int = 0
    review_bytes: int = 0
    est_tokens: int = 0


def cmd_receipts(cadre_env: CadreEnv, argv: Sequence[str]) -> int:
    """Aggregate `slots.tsv` spend & completion counts by `(family, schema, model)`."""
    roots = [Path(a) for a in argv] if argv else [cadre_env.home / "reviews"]
    for root in roots:
        if not root.is_dir():
            raise UsageError(f"receipts: not a directory: {root}")

    slot_files_set: set[str] = set()
    for root in roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            if "slots.tsv" in filenames:
                p = Path(dirpath) / "slots.tsv"
                if p.is_file():
                    slot_files_set.add(str(p))
    slot_files = sorted(slot_files_set)
    if not slot_files:
        raise UsageError("receipts: no slots.tsv found")

    buckets: dict[tuple[str, str, str], _ReceiptBucket] = {}
    fam_schemas: dict[str, set[str]] = {}
    missing_prompt = 0
    harnesses: set[str] = set()
    no_harness = 0
    named_model = 0
    seat_models: dict[str, list[str]] = {}

    for filename in slot_files:
        lines = Path(filename).read_text(encoding="utf-8", errors="replace").splitlines()
        mcol = 11  # 0-based index for 1-based column 12
        for idx, line in enumerate(lines):
            cols = line.split("\t")
            if idx == 0 and len(cols) >= 2 and cols[0] == "panel" and cols[1] == "slot":
                mcol = -1
                for ci, cname in enumerate(cols):
                    if cname == "model":
                        mcol = ci
                continue
            if len(cols) >= 2 and cols[0] == "panel" and cols[1] == "slot":
                continue
            if len(cols) < 5 or not cols[2]:
                continue

            panel_id = cols[0]
            slot_name = cols[1]
            fam = cols[2]
            state = cols[3]
            model = cols[mcol] if (mcol >= 0 and len(cols) > mcol) else ""
            schema = cols[7] if (len(cols) >= 8 and cols[7].isdigit()) else "?"

            key = (fam, schema, model)
            bucket = buckets.get(key)
            if bucket is None:
                bucket = _ReceiptBucket(family=fam, schema=schema, model=model)
                buckets[key] = bucket
            fam_schemas.setdefault(fam, set()).add(schema)

            bucket.seats += 1
            bucket.runs.add((filename, panel_id))

            if state == "ok":
                bucket.ok += 1
            elif state == "degraded":
                bucket.degraded += 1
            elif state == "inconclusive":
                bucket.inconclusive += 1
            elif state == "skipped":
                bucket.skipped += 1
            else:
                bucket.failed += 1

            review = int(cols[4]) if cols[4].isdigit() else 0
            bucket.review_bytes += review

            if len(cols) >= 6 and cols[5].isdigit():
                bucket.secs += int(cols[5])
                bucket.have_secs = True

            prompt = 0
            if len(cols) < 7 or not cols[6]:
                missing_prompt += 1
            elif cols[6].isdigit():
                prompt = int(cols[6])
                bucket.prompt_bytes += prompt
            else:
                missing_prompt += 1

            bucket.est_tokens += (prompt + review) // 4

            if len(cols) >= 11 and cols[10]:
                harnesses.add(cols[10])
            else:
                no_harness += 1

            if model:
                named_model += 1
                mlist = seat_models.setdefault(slot_name, [])
                if model not in mlist:
                    mlist.append(model)

    ordered = sorted(
        buckets.values(),
        key=lambda b: (-b.est_tokens, b.family, b.schema, b.model),
    )

    print(
        f"{'FAMILY':<24s} {'RUNS':>5s} {'SEATS':>5s} {'OK':>4s} {'DEGRADED':>8s} "
        f"{'INCONCLUSIVE':>12s} {'FAILED':>6s} {'SKIPPED':>7s} {'SECS':>8s} "
        f"{'PROMPT_KB':>10s} {'REVIEW_KB':>10s} {'EST. TOKENS':>11s} {'SCHEMA':>7s}  MODEL"
    )
    for b in ordered:
        sec_str = str(b.secs) if b.have_secs else ""
        print(
            f"{b.family:<24s} {len(b.runs):>5d} {b.seats:>5d} {b.ok:>4d} {b.degraded:>8d} "
            f"{b.inconclusive:>12d} {b.failed:>6d} {b.skipped:>7d} {sec_str:>8s} "
            f"{b.prompt_bytes / 1024.0:>10.1f} {b.review_bytes / 1024.0:>10.1f} "
            f"{b.est_tokens:>11d} {b.schema:>7s}  {b.model}"
        )

    if missing_prompt > 0:
        print()
        print(f"{missing_prompt} rows predate prompt-byte capture; their prompt spend is not counted.")

    spanning = sorted(fam for fam, schemas in fam_schemas.items() if len(schemas) > 1)
    if spanning:
        print()
        print(f"Listed on more than one row, one per slots.tsv schema: {', '.join(spanning)}.")
        print(
            "Those rows are NOT comparable and were not added together. "
            "Schema ? predates the column and spans the change to what a failed seat's SECS means."
        )

    sorted_harnesses = sorted(harnesses)
    if len(sorted_harnesses) > 1:
        print()
        print(
            f"Harness: these rows span {len(sorted_harnesses)} versions "
            f"({', '.join(sorted_harnesses)}). Seats measured under different harnesses "
            "are not a like-for-like comparison."
        )
    elif len(sorted_harnesses) == 1:
        print()
        if no_harness == 0:
            print(f"Harness: every row ran against {sorted_harnesses[0]}.")
        else:
            print(f"Harness: every row that names one ran against {sorted_harnesses[0]}.")

    model_splits = sorted(
        (seat, models) for seat, models in seat_models.items() if len(models) > 1
    )
    if model_splits:
        print()
        for seat, models in model_splits:
            print(
                f"Model: seat {seat} was served by {len(models)} different model sets "
                f"({'; '.join(models)}). Its rows above are listed per set and were not added together."
            )
    elif named_model > 0:
        print()
        print("Model: every seat that names its served model was served by one model set.")

    if no_harness > 0:
        if not sorted_harnesses:
            print()
        print(f"Harness: {no_harness} row(s) name none, so whether they match the rest is unknown.")
    return 0


@dataclass
class _SeatUnit:
    state: str = ""
    secs: int | None = None
    ts: int = 0


def cmd_seats(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    now: int | None = None,
) -> int:
    """Summarize per-seat health across `runs.jsonl` files on disk."""
    roots: list[Path] = []
    last = 5
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--last":
            if i + 1 >= len(argv) or not argv[i + 1]:
                raise UsageError("--last needs a count")
            val = argv[i + 1]
            if not val.isdigit():
                raise UsageError("seats: --last takes a whole number of panels")
            last = int(val)
            if last < 1:
                raise UsageError("seats: --last must be at least 1")
            i += 2
        elif arg == "--all":
            last = 0
            i += 1
        elif arg in ("-h", "--help"):
            print("usage: cadre seats [--last N | --all] [dir ...]")
            print("  Per-seat health over the panels on disk. Defaults to $CADRE_HOME/reviews")
            print("  and to each seat's 5 most recent panels.")
            return 0
        elif arg.startswith("-"):
            raise UsageError(f"seats: unknown option {arg}")
        else:
            roots.append(Path(arg))
            i += 1

    if not roots:
        roots = [cadre_env.home / "reviews"]
    for root in roots:
        if not root.is_dir():
            raise UsageError(f"seats: not a directory: {root}")

    logs_set: set[str] = set()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, topdown=True):
            # Prune parked stale directories (`<label>.stale.<epoch>...`).
            dirnames[:] = [d for d in dirnames if not fnmatch.fnmatchcase(d, "*.stale.*")]
            if "runs.jsonl" in filenames:
                p = Path(dirpath) / "runs.jsonl"
                if p.is_file():
                    logs_set.add(os.path.realpath(p))
    logs = sorted(logs_set)
    if not logs:
        roots_str = " ".join(str(r) for r in roots)
        raise UsageError(f"seats: no runs.jsonl found under {roots_str}")

    # seat -> list of unit keys (in insertion order) and unit records
    seat_units: dict[str, dict[tuple[int, str], _SeatUnit]] = {}
    seat_family: dict[str, str] = {}
    saw_complete = False

    for log_idx, log_path in enumerate(logs, start=1):
        for ev in read_events(log_path, event_type="complete"):
            saw_complete = True
            seat = str(ev.get("seat") or "")
            if not seat:
                continue
            panel = str(ev.get("panel") or "")
            pass_name = str(ev.get("pass") or "")
            run_id = "" if ev.get("run") is None else str(ev.get("run"))
            unit_label = panel if panel else f"{pass_name}#{run_id}"
            unit_key = (log_idx, unit_label)

            units = seat_units.setdefault(seat, {})
            unit = units.get(unit_key)
            if unit is None:
                unit = _SeatUnit()
                units[unit_key] = unit

            unit.state = "" if ev.get("state") is None else str(ev.get("state"))
            raw_secs = ev.get("secs")
            if isinstance(raw_secs, int) and not isinstance(raw_secs, bool) and raw_secs >= 0:
                unit.secs = raw_secs
            elif isinstance(raw_secs, str) and raw_secs.isdigit():
                unit.secs = int(raw_secs)
            else:
                unit.secs = None

            fam = str(ev.get("family") or "")
            if fam:
                seat_family[seat] = fam

            raw_ts = ev.get("ts")
            if isinstance(raw_ts, int) and not isinstance(raw_ts, bool) and raw_ts >= 0:
                unit.ts = raw_ts
            elif isinstance(raw_ts, str) and raw_ts.isdigit():
                unit.ts = int(raw_ts)

    if not saw_complete:
        roots_str = " ".join(str(r) for r in roots)
        raise UsageError(f"seats: no completed seats recorded under {roots_str}")

    now_ts = int(time.time()) if now is None else int(now)
    rows: list[tuple[int, int, str, str, int, int, int, int, int, int, str, str, str, str]] = []
    total_skip = 0
    scored = 0
    unknown_states: set[str] = set()

    for seat, units in seat_units.items():
        # Python's Timsort is stable: sorting by -ts preserves original order on ties
        # just like awk's insertion sort with `uts[ord[j]] < uts[v]`.
        ordered_units = sorted(units.values(), key=lambda u: u.ts, reverse=True)
        selected = ordered_units[:last] if (last > 0 and last < len(ordered_units)) else ordered_units
        keep = len(selected)

        ok = deg = inc = fail = skip = 0
        sum_secs = 0
        n_secs = 0
        newest = 0
        for u in selected:
            if u.ts > newest:
                newest = u.ts
            st = u.state
            if st == "ok":
                ok += 1
                if u.secs is not None:
                    sum_secs += u.secs
                    n_secs += 1
            elif st == "degraded":
                deg += 1
            elif st == "inconclusive":
                inc += 1
            elif st == "skipped":
                skip += 1
            elif st == "failed":
                fail += 1
            else:
                fail += 1
                unknown_states.add(st if st else "(empty)")

        ran = ok + deg + inc + fail
        rate = (ok * 100.0) / ran if ran > 0 else -1.0
        mean = (sum_secs / n_secs) if n_secs > 0 else -1.0

        health = ""
        rank = 2
        if ran == 0:
            health = "NEVER RAN, every panel skipped it"
            rank = 4
        elif ran < 3:
            plural = "" if ran == 1 else "s"
            health = f"NOT ENOUGH DATA, {ran} panel{plural}"
            rank = 3
        else:
            if rate < 80.0:
                health = "UNRELIABLE"
                rank = 0
            if mean >= 0.0 and mean > 120.0:
                health = f"{health} + TOO SLOW" if health else "TOO SLOW"
                if health == "TOO SLOW":
                    rank = 1
            if not health:
                health = "ok"
                rank = 2

        rate_tenths = 9990 if rate < 0.0 else int(rate * 10.0 + 0.5)
        rate_str = "-" if rate < 0.0 else f"{rate:.0f}%"
        mean_str = "?" if mean < 0.0 else f"{mean:.0f}"
        last_str = f"{int((now_ts - newest) / 86400)}d" if newest > 0 else "?"
        fam_str = seat_family.get(seat) or "?"

        rows.append(
            (rank, rate_tenths, seat, fam_str, keep, ok, deg, inc, fail, skip, rate_str, mean_str, last_str, health)
        )
        total_skip += skip
        if ran >= 3:
            scored += 1

    rows.sort(key=lambda r: (r[0], r[1], r[2]))

    print(
        f"{'SEAT':<30s} {'FAMILY':<10s} {'PANELS':>6s} {'OK':>4s} {'DEGR':>5s} "
        f"{'INCONCL':>7s} {'FAILED':>6s} {'SKIP':>5s} {'OK_RATE':>6s} {'MEAN_SEC':>7s} "
        f"{'LAST':>5s}  HEALTH"
    )
    for _rank, _rt, seat, fam_str, keep, ok, deg, inc, fail, skip, rate_str, mean_str, last_str, health in rows:
        print(
            f"{seat:<30s} {fam_str:<10s} {keep:>6d} {ok:>4d} {deg:>5d} {inc:>7d} "
            f"{fail:>6d} {skip:>5d} {rate_str:>6s} {mean_str:>7s} {last_str:>5s}  {health}"
        )

    print()
    if last == 0:
        print("Window: every panel on disk, per seat. PANELS is how many that was.")
    else:
        print(f"Window: each seat's {last} most recent panels. PANELS is how many it was actually in.")
    print("UNRELIABLE is ok on under 80% of the panels it ran in. TOO SLOW is over 120s mean")
    print("on the ones it succeeded in -- read the cause before swapping, it is usually a")
    print("reasoning-effort setting and not a bad model.")
    if scored == 0:
        print("No seat has three panels in this window yet, so nothing here is a verdict.")
    if total_skip > 0:
        print(f"{total_skip} skipped panel(s) are in SKIP and in no rate: a gated seat, one whose")
        print("usage window was closed, or one whose model is not served never ran, and an")
        print("absence is not a failure.")
    if unknown_states:
        joined = ", ".join(sorted(unknown_states))
        print(f"Unrecognised state(s) counted against the seat: {joined}. A reader older than")
        print("the record is the likely cause; check lib/common.sh classify_run before trusting the rates.")
    return 0
