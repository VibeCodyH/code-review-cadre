"""Live multi-reviewer panel orchestration (`cadre review`).

Replaces `cmd_review` / `claim_*` in `bin/cadre` and `lib/run-review.sh` with
exact schema, artifact, exit-code, and byte-identity parity.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Mapping, Sequence

from ..core.agent import (
    AdapterInfo,
    capability_block,
    dead_cached,
    dead_record,
    inspect_adapters,
    retry_wait,
    scrubbed_env,
    seat_probe,
    window_closed_until,
    window_record,
)
from ..core.classify import (
    classify_run,
    epoch_iso,
    failure_phrase,
    misconfigured_line,
    provider_window_closed,
    quota_exhausted,
    rate_limited,
)
from ..core.errors import UsageError
from ..core.git_ops import (
    DiffCheckout,
    TargetCheckout,
    build_diff_checkout,
    build_target_checkout,
    detect_language,
    run_git,
    secrets_preflight,
)
from ..core.hashing import adapter_sha, content_sha, harness_sha, sha256_bytes
from ..core.paths import CadreEnv, is_same_or_inside, slug
from ..core.prompts import render_review_prompt, run_prerun
from ..core.records import (
    SLOTS_SCHEMA_V,
    meta_field,
    meta_num,
    read_events,
    record_event,
)
from ..core.specs import (
    SeatEntry,
    lineage_summary,
    parse_roster,
    quota_pool_key,
    select_roster,
    spec_agent,
    spec_family,
    spec_model,
)
from .claim_lock import claim_dir_fresh, claim_live, claim_pstart, claim_review
from .claims import engine_write_findings
from .rebut import RebuttalResult, rebut_votes, run_rebuttal_round
from .review_report import (
    ManifestContext,
    build_slot_rows,
    write_manifest,
    write_report_md,
    write_slots_tsv,
)
from .synthesize import cmd_synthesize

_LABEL_BAD_RE = re.compile(r"[^a-zA-Z0-9_-]")
_STATE_RANK = {"ok": 4, "degraded": 3, "inconclusive": 2, "failed": 1}


def _int_env(e: Mapping[str, str], name: str, default: int) -> int:
    raw = e.get(name, "")
    if raw and raw.isdigit():
        return int(raw)
    return default


def _nonempty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


# ---- Diff gate measurement and roster evaluation -----------------------------


@dataclass(frozen=True)
class DiffMetrics:
    lines: int
    files: int
    has_nontest: bool
    has_test: bool
    paths: tuple[str, ...]


def _measure_diff_gates(repo: Path, base: str) -> DiffMetrics:
    """Measure tracked + untracked diff against `base^{tree}` for `?` roster gates."""
    stash_proc = run_git(repo, ["stash", "create", "cadre seat gates"])
    if stash_proc.returncode != 0:
        raise UsageError(
            f"git stash create failed in {repo} (exit {stash_proc.returncode}).\n"
            "       Cadre cannot snapshot the working tree, and reviewing HEAD instead would\n"
            "       silently drop your changes. Check for an unresolved merge or a bad index."
        )
    gate_snap = stash_proc.stdout.strip()
    if not gate_snap:
        head_proc = run_git(repo, ["rev-parse", "--verify", "HEAD"])
        if head_proc.returncode != 0:
            raise UsageError("cannot resolve HEAD")
        gate_snap = head_proc.stdout.strip()

    idx_fd, idx_name = tempfile.mkstemp(prefix="cadre-gate-index.")
    os.close(idx_fd)
    idx_path = Path(idx_name)
    idx_path.unlink(missing_ok=True)
    git_env = dict(os.environ)
    git_env["GIT_INDEX_FILE"] = str(idx_path)

    try:
        if (
            subprocess.run(
                ["git", "-C", str(repo), "read-tree", gate_snap],
                env=git_env,
                capture_output=True,
                check=False,
            ).returncode
            != 0
        ):
            raise UsageError("could not snapshot the tracked files for seat gates")

        ls_proc = run_git(repo, ["ls-files", "-z", "--others", "--exclude-standard"], text=False)
        if ls_proc.returncode != 0:
            raise UsageError("could not snapshot untracked files for seat gates")
        if ls_proc.stdout:
            upd = subprocess.run(
                ["git", "-C", str(repo), "update-index", "-z", "--add", "--stdin"],
                input=ls_proc.stdout,
                env=git_env,
                capture_output=True,
                check=False,
            )
            if upd.returncode != 0:
                raise UsageError("could not snapshot untracked files for seat gates")

        wt = subprocess.run(
            ["git", "-C", str(repo), "write-tree"],
            env=git_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if wt.returncode != 0:
            raise UsageError("could not write the review tree for seat gates")
        gate_tree = wt.stdout.strip()
    finally:
        idx_path.unlink(missing_ok=True)

    ns = run_git(
        repo,
        ["diff", "--numstat", "-z", "--find-renames", f"{base}^{{tree}}", gate_tree],
        text=False,
    )
    if ns.returncode != 0:
        raise UsageError("could not measure the review diff for seat gates")

    diff_lines = 0
    diff_files = 0
    paths: list[str] = []
    tokens = ns.stdout.split(b"\0")
    i = 0
    while i < len(tokens):
        raw_rec = tokens[i]
        i += 1
        if not raw_rec:
            continue
        rec = raw_rec.decode("utf-8", errors="replace")
        parts = rec.split("\t", 2)
        if len(parts) < 3:
            continue
        added_s, deleted_s, path_s = parts
        diff_files += 1
        if added_s != "-" and added_s.isdigit():
            diff_lines += int(added_s)
        if deleted_s != "-" and deleted_s.isdigit():
            diff_lines += int(deleted_s)
        if not path_s:
            if i + 1 < len(tokens):
                old_p = tokens[i].decode("utf-8", errors="replace")
                new_p = tokens[i + 1].decode("utf-8", errors="replace")
                i += 2
                paths.append(old_p)
                paths.append(new_p)
        else:
            paths.append(path_s)

    has_test = False
    has_nontest = False
    for p in paths:
        low = p.lower()
        if "test" in low or "spec" in low:
            has_test = True
        else:
            has_nontest = True

    return DiffMetrics(
        lines=diff_lines,
        files=diff_files,
        has_nontest=has_nontest,
        has_test=has_test,
        paths=tuple(paths),
    )


def _evaluate_roster_gates(
    entries: Sequence[SeatEntry],
    *,
    full: bool,
    all_seats: bool,
    metrics: DiffMetrics | None,
) -> tuple[list[str], list[tuple[str, str, str]], dict[str, int]]:
    """Partition roster entries into dispatched specs, skipped rows, and per-spec rolls."""
    specs: list[str] = []
    skipped: list[tuple[str, str, str]] = []
    rolls: dict[str, int] = {}

    for entry in entries:
        if entry.rolls > 1:
            rolls[entry.spec] = entry.rolls
        q_gates = [g for g in entry.gates if g.startswith("?")]
        if full or all_seats or not q_gates or metrics is None:
            specs.append(entry.spec)
            continue

        failed_gate = ""
        failed_reason = ""
        for gate in q_gates:
            if gate.startswith("?min-lines="):
                n = int(gate.split("=", 1)[1])
                if metrics.lines < n:
                    failed_gate = gate
                    failed_reason = f"diff is {metrics.lines} lines"
                    break
            elif gate.startswith("?min-files="):
                n = int(gate.split("=", 1)[1])
                if metrics.files < n:
                    failed_gate = gate
                    failed_reason = f"diff touches {metrics.files} files"
                    break
            elif gate == "?untested":
                if not metrics.has_nontest:
                    failed_gate = gate
                    failed_reason = "diff has no non-test file"
                    break
                if metrics.has_test:
                    failed_gate = gate
                    failed_reason = "diff includes a test file"
                    break
            elif gate.startswith("?paths="):
                needle = gate.split("=", 1)[1]
                if not any(needle in p for p in metrics.paths):
                    failed_gate = gate
                    failed_reason = "no changed path contains the literal substring"
                    break

        if failed_gate:
            skipped.append((entry.spec, failed_gate, failed_reason))
        else:
            specs.append(entry.spec)

    return specs, skipped, rolls


# ---- Seat execution and roll union -------------------------------------------


@dataclass
class _PanelRuntime:
    cadre_env: CadreEnv
    out_dir: Path
    workdir: Path
    template_dir: Path
    runlog: Path
    base: str
    prompt_path: Path
    prompt_sha: str
    harness_sha: str
    change_lang: str
    adapter_info: Mapping[str, AdapterInfo]
    scrub_env: Mapping[str, str]
    max_retries: int
    retry_base: int
    timeout: int


def _artifact_bytes(out: Path, sl: str) -> int:
    for suffix in (".md", ".md.partial", ".md.inconclusive", ".md.failed"):
        p = out / f"{sl}{suffix}"
        if _nonempty(p):
            return p.stat().st_size
    return 0


def _record_complete_event(
    rt: _PanelRuntime,
    *,
    sl: str,
    spec: str,
    state: str,
    rc: int | None,
    secs: int | None,
    prompt_bytes: int,
    p_sha: str,
    a_sha: str,
    meta_path: Path,
    event: str = "complete",
    roll: int | None = None,
) -> None:
    fields: dict[str, object] = {
        "event": event,
        "panel": rt.out_dir.name,
        "seat": spec,
        "family": spec_family(spec),
        "slug": sl,
    }
    if roll is not None:
        fields["roll"] = roll
    fields.update(
        {
            "state": state,
            "rc": rc,
            "secs": secs,
            "bytes": _artifact_bytes(rt.out_dir, sl),
            "prompt_bytes": prompt_bytes,
            "v": SLOTS_SCHEMA_V,
            "prompt_sha": p_sha,
            "adapter_sha": a_sha,
            "harness_sha": rt.harness_sha,
            "model": meta_field(meta_path, "model"),
            "adapter_note": meta_field(meta_path, "note"),
            "adapter_attempts": meta_num(meta_path, "attempts"),
            "finish_reason": meta_field(meta_path, "finish"),
            "completion_tokens": meta_num(meta_path, "completion_tokens"),
            "output_cap": meta_num(meta_path, "output_cap"),
            "language": rt.change_lang,
            "ts": int(time.time()),
        }
    )
    record_event(rt.runlog, fields)


@dataclass(frozen=True)
class _SeatRunResult:
    state: str
    log: str
    prompt_bytes: int
    prompt_sha: str
    adapter_sha: str
    declared_model: str


def _run_one_seat(
    rt: _PanelRuntime,
    spec: str,
    checkout_idx: str,
    *,
    roll: int | None = None,
    kind: str = "review",
    rebut_prompt_path: Path | None = None,
    rebut_prompt_sha: str = "",
    rebut_n: int = 0,
) -> _SeatRunResult:
    sl = slug(spec)
    who = spec
    evd = "dispatch"
    evc = "complete"
    pf = rt.prompt_path
    psha_val = rt.prompt_sha
    if roll is not None:
        sl = f"{sl}.r{roll}"
        who = f"{spec} roll {roll}"
        evd = "roll_dispatch"
        evc = "roll_complete"
    if kind == "rebut":
        sl = f"{sl}.rebut"
        who = f"{spec} rebuttal"
        evd = "rebut_dispatch"
        evc = "rebut_complete"
        assert rebut_prompt_path is not None
        pf = rebut_prompt_path
        psha_val = rebut_prompt_sha

    f = rt.out_dir / f"{sl}.md"
    part = Path(f"{f}.part")
    part_meta = Path(f"{f}.part.meta")
    agent = spec_agent(spec)
    model = spec_model(spec)
    info = rt.adapter_info.get(spec)
    a_sha = adapter_sha(agent, rt.cadre_env, files=info.files if info is not None else None)
    p_sha = ""
    prompt_bytes = 0
    logs: list[str] = []

    disp_fields: dict[str, object] = {
        "event": evd,
        "panel": rt.out_dir.name,
        "seat": spec,
        "family": spec_family(spec),
        "slug": sl,
    }
    if roll is not None:
        disp_fields["roll"] = roll
    disp_fields.update({"language": rt.change_lang, "ts": int(time.time())})
    record_event(rt.runlog, disp_fields)

    if info is None or not info.installed:
        failed_dest = Path(f"{f}.failed")
        failed_dest.write_text(f"NOT INSTALLED: {agent} is not on PATH\n", encoding="utf-8")
        logs.append(f"  {who}: NOT INSTALLED\n")
        _record_complete_event(
            rt,
            sl=sl,
            spec=spec,
            state="failed",
            rc=None,
            secs=None,
            prompt_bytes=0,
            p_sha="",
            a_sha=a_sha,
            meta_path=part_meta,
            event=evc,
            roll=roll,
        )
        return _SeatRunResult("failed", "".join(logs), 0, "", a_sha, "")

    seat_dir = rt.workdir / f"r{checkout_idx}"
    try:
        shutil.copytree(rt.template_dir, seat_dir, symlinks=True)
    except OSError:
        Path(f"{f}.failed").write_text("checkout copy failed\n", encoding="utf-8")
        _record_complete_event(
            rt,
            sl=sl,
            spec=spec,
            state="failed",
            rc=None,
            secs=None,
            prompt_bytes=0,
            p_sha="",
            a_sha=a_sha,
            meta_path=part_meta,
            event=evc,
            roll=roll,
        )
        return _SeatRunResult("failed", "".join(logs), 0, "", a_sha, "")

    if not info.promptless:
        prompt_bytes = pf.stat().st_size
        p_sha = psha_val

    t0 = int(time.time())
    attempt = 1
    rc = 0
    cmd = [str(rt.cadre_env.root / "bin" / "agentcall"), agent, "-d", str(seat_dir), "-m", "ro"]
    if model:
        cmd.extend(["-M", model])

    try:
        while True:
            part_meta.unlink(missing_ok=True)
            metad = Path(tempfile.mkdtemp(prefix="cadre-rmeta."))
            meta = metad / "state"
            try:
                call_env = dict(rt.scrub_env)
                call_env["CADRE_AGENTS_D"] = str(rt.cadre_env.agents_d)
                call_env["CADRE_PASS_BASE"] = rt.base
                call_env["CADRE_RUN_META"] = str(meta)
                with pf.open("rb") as stdin_f, part.open("wb") as out_f:
                    proc = subprocess.run(
                        cmd,
                        env=call_env,
                        stdin=stdin_f,
                        stdout=out_f,
                        stderr=subprocess.STDOUT,
                        check=False,
                    )
                rc = proc.returncode
            finally:
                if _nonempty(meta):
                    shutil.move(str(meta), str(part_meta))
                shutil.rmtree(metad, ignore_errors=True)

            if classify_run(part, rc) != "failed":
                break
            if provider_window_closed(part):
                until_iso = window_record(rt.cadre_env, spec, part)
                head160 = part.read_bytes()[:160].decode("utf-8", errors="replace").replace("\n", " ")
                orig = part.read_bytes()
                part.write_bytes(
                    f"DID NOT COMPLETE, provider usage window closed, not retried: {head160}\n".encode(
                        "utf-8"
                    )
                    + orig
                )
                logs.append(
                    f"  {who}: ⏸ usage window CLOSED, not a rate limit; not retried; "
                    f"seat skipped until {until_iso}\n"
                )
                break
            if quota_exhausted(part):
                head160 = part.read_bytes()[:160].decode("utf-8", errors="replace").replace("\n", " ")
                orig = part.read_bytes()
                part.write_bytes(
                    f"DID NOT COMPLETE, out of budget, not retried: {head160}\n".encode("utf-8")
                    + orig
                )
                logs.append(f"  {who}: ⛔ OUT OF BUDGET, not a rate limit; not retried\n")
                break
            if not rate_limited(part):
                break
            if attempt >= rt.max_retries:
                orig = part.read_bytes()
                part.write_bytes(
                    f"DID NOT COMPLETE, rate limited, gave up after {attempt} attempts.\n".encode(
                        "utf-8"
                    )
                    + orig
                )
                break
            w = retry_wait(attempt, base=rt.retry_base)
            logs.append(
                f"  {who}: rate limited, waiting {w}s ({attempt + 1}/{rt.max_retries})\n"
            )
            time.sleep(w)
            attempt += 1

        took = int(time.time()) - t0
        state = classify_run(part, rc)
        if kind == "rebut" and state in ("ok", "inconclusive"):
            state = "ok" if rebut_votes(part, rebut_n) else "inconclusive"

        if state == "ok":
            shutil.move(str(part), str(f))
            logs.append(f"  {who}: {f.stat().st_size} bytes in {took}s\n")
        elif state == "degraded":
            dest = Path(f"{f}.partial")
            shutil.move(str(part), str(dest))
            logs.append(
                f"  {who}: DEGRADED after {took}s, stopped early, partial review kept as {dest.name}\n"
            )
        elif state == "inconclusive":
            dest = Path(f"{f}.inconclusive")
            shutil.move(str(part), str(dest))
            logs.append(
                f"  {who}: INCONCLUSIVE after {took}s (rc={rc}), returned text but no review, "
                f"kept as {dest.name}\n"
            )
        else:
            dest = Path(f"{f}.failed")
            shutil.move(str(part), str(dest))
            phrase = failure_phrase(dest, rc, took, timeout=rt.timeout)
            logs.append(f"  {who}: {phrase}, kept as {dest.name}\n")

        _record_complete_event(
            rt,
            sl=sl,
            spec=spec,
            state=state,
            rc=rc,
            secs=took,
            prompt_bytes=prompt_bytes,
            p_sha=p_sha,
            a_sha=a_sha,
            meta_path=part_meta,
            event=evc,
            roll=roll,
        )
        declared_model = meta_field(part_meta, "model")
        return _SeatRunResult(state, "".join(logs), prompt_bytes, p_sha, a_sha, declared_model)
    finally:
        part_meta.unlink(missing_ok=True)
        shutil.rmtree(seat_dir, ignore_errors=True)


def _union_rolls(
    rt: _PanelRuntime,
    spec: str,
    n: int,
    roll_results: Sequence[_SeatRunResult],
) -> tuple[str, int, str]:
    """Merge `n` rolls of `spec` into one seat artifact, completion event, and log."""
    sl = slug(spec)
    f = rt.out_dir / f"{sl}.md"
    best = "failed"
    for res in roll_results:
        if _STATE_RANK.get(res.state, 1) > _STATE_RANK.get(best, 1):
            best = res.state

    out_chunks: list[str] = []
    if best == "failed":
        ml = misconfigured_line(rt.out_dir / f"{sl}.r1.md.failed")
        if ml:
            out_chunks.append(ml + "\n")
    out_chunks.append(
        f"_This seat ran {n} times on the same change. Below is the union of those rolls: "
        "one reviewer, counted once. What one roll names and another does not is run-to-run "
        "variance inside one reviewer, not a disagreement._\n"
    )

    okn = 0
    total_pb = 0
    logs: list[str] = []
    models: list[str] = []

    for k, res in enumerate(roll_results, start=1):
        rsl = f"{sl}.r{k}"
        if res.state == "ok":
            okn += 1
            out_chunks.append(f"\n----- roll {k} of {n}: ok -----\n\n")
            p = rt.out_dir / f"{rsl}.md"
            if p.is_file():
                out_chunks.append(p.read_bytes().decode("utf-8", errors="replace"))
        elif res.state == "degraded":
            out_chunks.append(
                f"\n----- roll {k} of {n}: degraded, stopped early; "
                "what it does not mention past that point is not covered -----\n\n"
            )
            p = rt.out_dir / f"{rsl}.md.partial"
            if p.is_file():
                out_chunks.append(p.read_bytes().decode("utf-8", errors="replace"))
        elif res.state == "inconclusive":
            out_chunks.append(
                f"\n----- roll {k} of {n}: inconclusive, returned text but no review; "
                f"see {rsl}.md.inconclusive -----\n"
            )
        else:
            out_chunks.append(f"\n----- roll {k} of {n}: failed; see {rsl}.md.failed -----\n")

        logs.append(res.log)
        total_pb += res.prompt_bytes
        if res.state == best and res.declared_model:
            models.append(res.declared_model)

    uniq_models = sorted(set(models))
    chosen_model = ""
    if len(uniq_models) == 1:
        chosen_model = uniq_models[0]
    elif len(uniq_models) > 1:
        logs.append(
            f"  {spec}: rolls declared different models ({' '.join(uniq_models)} ); "
            "seat row leaves model empty\n"
        )

    secs: int | None = None
    bestrc: int | None = None
    prefix = f"{sl}.r"
    for ev in read_events(rt.runlog, event_type="roll_complete"):
        ev_slug = str(ev.get("slug") or "")
        if not ev_slug.startswith(prefix) or not ev_slug[len(prefix) :].isdigit():
            continue
        ev_secs = ev.get("secs")
        if isinstance(ev_secs, int):
            secs = (secs or 0) + ev_secs
        if ev.get("state") == best and bestrc is None:
            ev_rc = ev.get("rc")
            if isinstance(ev_rc, int):
                bestrc = ev_rc

    dest_map = {
        "ok": f,
        "degraded": Path(f"{f}.partial"),
        "inconclusive": Path(f"{f}.inconclusive"),
    }
    dest = dest_map.get(best, Path(f"{f}.failed"))
    dest.write_text("".join(out_chunks), encoding="utf-8")

    part_meta = Path(f"{f}.part.meta")
    if chosen_model:
        part_meta.write_text(f"model={chosen_model}\n", encoding="utf-8")
    else:
        part_meta.unlink(missing_ok=True)

    logs.append(f"  {spec}: union of {n} rolls, {okn} complete -> {best}\n")
    r1 = roll_results[0]
    _record_complete_event(
        rt,
        sl=sl,
        spec=spec,
        state=best,
        rc=bestrc,
        secs=secs,
        prompt_bytes=total_pb,
        p_sha=r1.prompt_sha,
        a_sha=r1.adapter_sha,
        meta_path=part_meta,
    )
    part_meta.unlink(missing_ok=True)
    return best, okn, "".join(logs)


# ---- CLI helpers & main entry point ------------------------------------------


@dataclass(frozen=True)
class _ReviewArgs:
    full: bool
    all_seats: bool
    base: str
    since: str
    roster_arg: str
    jobs: int
    synth: str
    label: str
    prerun: str
    force: bool
    rebut: bool
    repo: str


def _parse_review_args(argv: Sequence[str], e: Mapping[str, str]) -> _ReviewArgs:
    full = False
    all_seats = False
    base = ""
    since = ""
    roster_arg = ""
    jobs_str = "1"
    synth = e.get("CADRE_SYNTH", "")
    label = ""
    prerun = e.get("CADRE_PRERUN", "")
    force = False
    rebut = False
    repo = ""

    args = list(argv)
    i = 0

    def _need_val(flag: str, msg: str) -> str:
        if i + 1 >= len(args) or not args[i + 1]:
            raise UsageError(msg)
        return args[i + 1]

    while i < len(args):
        tok = args[i]
        if tok == "--full":
            full = True
            i += 1
        elif tok == "--all-seats":
            all_seats = True
            i += 1
        elif tok == "--base":
            base = _need_val(tok, "--base needs a rev")
            i += 2
        elif tok == "--since":
            since = _need_val(tok, "--since needs a rev")
            i += 2
        elif tok == "--roster":
            roster_arg = _need_val(tok, "--roster needs specs")
            i += 2
        elif tok == "--jobs":
            jobs_str = _need_val(tok, "--jobs needs a number")
            i += 2
        elif tok == "--synth":
            synth = _need_val(tok, "--synth needs an agent spec")
            i += 2
        elif tok == "--label":
            label = _need_val(tok, "--label needs a name")
            i += 2
        elif tok == "--prerun":
            prerun = _need_val(tok, "--prerun needs a command")
            i += 2
        elif tok == "--force":
            force = True
            i += 1
        elif tok == "--rebut":
            rebut = True
            i += 1
        elif tok.startswith("-"):
            raise UsageError(f"review: unknown option '{tok}'")
        else:
            repo = tok
            i += 1

    if not jobs_str or not jobs_str.isdigit() or int(jobs_str) == 0:
        raise UsageError("--jobs must be a positive integer")

    return _ReviewArgs(
        full=full,
        all_seats=all_seats,
        base=base,
        since=since,
        roster_arg=roster_arg,
        jobs=int(jobs_str),
        synth=synth,
        label=label,
        prerun=prerun,
        force=force,
        rebut=rebut,
        repo=repo,
    )


def _no_roster_error(cadre_env: CadreEnv, e: Mapping[str, str]) -> UsageError:
    inspected = inspect_adapters(cadre_env, env=e)
    installed = [name for name, info in inspected.items() if info.installed]
    if installed:
        inst = ",".join(installed)
        return UsageError(
            "no roster. You have these installed, so this works right now:\n\n"
            f"       cadre review --roster {inst}\n\n"
            f"     To make it the default, put them in {cadre_env.home / 'roster'} one per line.\n"
            "     Once you have graded passes, 'cadre panel --save' writes that file for you."
        )
    return UsageError(
        "no roster, and none of cadre's adapters are on your PATH.\n"
        "     Install a reviewer CLI first: 'agentcall --list' shows what ships.\n"
        "     With no subscription, CodeRabbit's free tier is the shortest route in."
    )


def _resolve_default_base(repo: Path) -> str:
    sr = run_git(repo, ["symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"])
    db = sr.stdout.strip() if sr.returncode == 0 else ""
    if not db:
        for cand in ("main", "master"):
            if run_git(repo, ["rev-parse", "--verify", "-q", f"{cand}^{{commit}}"]).returncode == 0:
                db = cand
                break
    if not db:
        raise UsageError(
            "cannot find a default branch to diff against.\n"
            "     Pass --base explicitly, e.g. --base HEAD~1 or --base origin/main."
        )
    mb = run_git(repo, ["merge-base", "HEAD", db])
    if mb.returncode != 0 or not mb.stdout.strip():
        raise UsageError(f"no merge-base between HEAD and {db}. Pass --base explicitly.")
    base = mb.stdout.strip()
    print(f"base: {db} -> {base[:9]}")
    return base


def _warn_correlations(specs: Sequence[str], jobs: int) -> None:
    _nl, _ns, dup_fams = lineage_summary(specs)
    for fam, members in dup_fams:
        names = ", ".join(members)
        print(f"⚠ {names} are both {fam} models. That is one lineage in two seats:")
        print("  they fail in the same places, so agreement between them is not")
        print("  evidence and a [2/n] tag overstates the panel.")

    if jobs > 1:
        pool_map: dict[str, list[str]] = {}
        for sp in specs:
            pool_map.setdefault(quota_pool_key(sp), []).append(sp)
        for pool in sorted(pool_map):
            members = pool_map[pool]
            if len(members) >= 2:
                names = ", ".join(members)
                print(
                    f"⚠ {names} draw on the same account ({pool}). --jobs {jobs} makes them"
                )
                print("  compete for one rate limit, and if it runs out they go dark")
                print("  TOGETHER -- different models, one point of failure.")


@dataclass(frozen=True)
class _PreparedCheckout:
    mode: str
    workdir: Path
    template: Path
    base: str
    since: str
    real_base: str
    real_snap: str
    real_since: str
    dirty: bool
    untracked_count: int
    base_tree: str
    since_tree: str
    reviewed_tree: str
    target_src: str = ""
    target_nfiles: int = 0
    target_kb: int = 0


def _prepare_checkout(
    cadre_env: CadreEnv,
    repo: Path,
    *,
    mode: str,
    base_rev: str,
    since_rev: str,
    env: Mapping[str, str],
) -> _PreparedCheckout:
    """Build synthetic diff/target checkout and run fail-closed secrets preflight."""
    if mode == "target":
        maxf_raw = env.get("CADRE_TARGET_MAX_FILES", "2000")
        maxk_raw = env.get("CADRE_TARGET_MAX_KB", "20480")
        if not maxf_raw.isdigit() or not maxk_raw.isdigit():
            raise UsageError("CADRE_TARGET_MAX_FILES and CADRE_TARGET_MAX_KB must be numbers")
        target_co: TargetCheckout = build_target_checkout(
            repo, cadre_env.work, max_files=int(maxf_raw), max_kb=int(maxk_raw)
        )
        workdir, tpl, base = target_co.workdir, target_co.template, target_co.base
        since = real_base = real_snap = real_since = ""
        dirty = False
        untracked_count = 0
        if target_co.excluded_ignored > 0:
            print(f"  {target_co.excluded_ignored} file(s) excluded by .gitignore")
        print(f"  {target_co.file_count} file(s), {target_co.total_kb}KB, from {repo}")
        target_src = target_co.source_kind
        target_nfiles = target_co.file_count
        target_kb = target_co.total_kb
    else:
        diff_co: DiffCheckout = build_diff_checkout(
            repo, base_rev, cadre_env.work, since_rev=since_rev
        )
        workdir, tpl, base, since = diff_co.workdir, diff_co.template, diff_co.base, diff_co.since
        real_base, real_snap, real_since = diff_co.real_base, diff_co.real_snap, diff_co.real_since
        dirty, untracked_count = diff_co.dirty, diff_co.untracked_count
        if untracked_count > 0:
            print(f"  carried {untracked_count} untracked file(s) into the checkout")
        target_src = ""
        target_nfiles = 0
        target_kb = 0

    try:
        base_tree = run_git(tpl, ["rev-parse", f"{base}^{{tree}}"]).stdout.strip()
        since_tree = run_git(tpl, ["rev-parse", f"{since}^{{tree}}"]).stdout.strip() if since else ""
        reviewed_tree = run_git(tpl, ["rev-parse", "HEAD^{tree}"]).stdout.strip() or "unknown"

        allow_secrets = env.get("CADRE_ALLOW_SECRETS") == "1"
        secrets_preflight(tpl, allow_secrets=allow_secrets)
        if since:
            sdir = workdir / "since-tree"
            sidx = workdir / "since.index"
            sdir.mkdir(parents=True, exist_ok=True)
            s_env = dict(os.environ, GIT_INDEX_FILE=str(sidx))
            r1 = subprocess.run(
                ["git", "-C", str(tpl), "read-tree", since],
                env=s_env,
                capture_output=True,
                check=False,
            )
            r2 = subprocess.run(
                ["git", "-C", str(tpl), "checkout-index", "-a", f"--prefix={sdir}/"],
                env=s_env,
                capture_output=True,
                check=False,
            )
            if r1.returncode != 0 or r2.returncode != 0:
                raise UsageError("could not write out the --since tree for the secrets preflight")
            print(f"  secrets preflight on the --since tree {real_since[:9]}")
            secrets_preflight(sdir, allow_secrets=allow_secrets)
            shutil.rmtree(sdir, ignore_errors=True)
            sidx.unlink(missing_ok=True)

        ls_s = run_git(tpl, ["ls-files", "-s"])
        if any(line.startswith("160000 ") for line in ls_s.stdout.splitlines()):
            print("  ⚠ submodules present; their contents are NOT in the checkout")

        return _PreparedCheckout(
            mode=mode,
            workdir=workdir,
            template=tpl,
            base=base,
            since=since,
            real_base=real_base,
            real_snap=real_snap,
            real_since=real_since,
            dirty=dirty,
            untracked_count=untracked_count,
            base_tree=base_tree,
            since_tree=since_tree,
            reviewed_tree=reviewed_tree,
            target_src=target_src,
            target_nfiles=target_nfiles,
            target_kb=target_kb,
        )
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise


def _run_prerun_stage(
    co: _PreparedCheckout,
    out_dir: Path,
    prerun_cmd: str,
    scrub_map: Mapping[str, str],
    env: Mapping[str, str],
) -> tuple[Path | None, int | None, int | None]:
    """Run optional `--prerun` pre-pass on a throwaway checkout copy."""
    if not prerun_cmd:
        return None, None, None
    out_dir.mkdir(parents=True, exist_ok=True)
    prerun_file = out_dir / "prerun.md"
    print(f"  running the pre-pass: {prerun_cmd}")
    pt0 = int(time.time())
    try:
        prerun_rc = run_prerun(
            co.template,
            co.workdir,
            prerun_cmd,
            prerun_file,
            scrubbed_env_map=scrub_map,
            timeout=_int_env(env, "CADRE_PRERUN_TIMEOUT", 600),
        )
    except UsageError as exc:
        raise UsageError(
            f"{exc}\n"
            "the --prerun command did not run. Fix it or drop --prerun;\n"
            "     handing reviewers a failed measurement as if it were a test result\n"
            "     is worse than handing them none."
        ) from exc
    prerun_secs = int(time.time()) - pt0
    if prerun_rc == 0:
        print("  pre-pass: exit 0")
    elif prerun_rc == 124:
        print("  ⚠ pre-pass TIMED OUT; reviewers are told so")
    else:
        print(f"  ⚠ pre-pass exit {prerun_rc}; reviewers are told so")
    return prerun_file, prerun_rc, prerun_secs


def _write_diff_and_prompt(
    cadre_env: CadreEnv,
    co: _PreparedCheckout,
    out_dir: Path,
    prerun_file: Path | None,
    env: Mapping[str, str],
) -> tuple[str, Path]:
    """Save `diff.patch`, `diff.sha256`, and rendered `prompt.txt` into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    diff_proc = run_git(
        co.template,
        [
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--binary",
            "--full-index",
            "--no-color",
            "--no-renames",
            "--no-relative",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--ignore-submodules=none",
            "--submodule=short",
            "--diff-algorithm=myers",
            "--no-indent-heuristic",
            co.base,
            "HEAD",
            "--",
        ],
        text=False,
    )
    if diff_proc.returncode != 0:
        raise UsageError("could not save the reviewed diff")
    (out_dir / "diff.patch").write_bytes(diff_proc.stdout)
    diff_sha = sha256_bytes(diff_proc.stdout)
    (out_dir / "diff.sha256").write_text(f"{diff_sha}\n", encoding="utf-8")

    prompt_path = out_dir / "prompt.txt"
    tpl_path = (
        cadre_env.prompt_file
        if cadre_env.prompt_file is not None
        else cadre_env.root / "lib" / "prompts" / ("review-live.md" if co.mode == "diff" else "review-target.md")
    )
    rendered = render_review_prompt(
        tpl_path,
        co.base,
        co.template,
        stack=env.get("CADRE_STACK", ""),
        test_cmd=env.get("CADRE_TEST_CMD") or None,
        prerun_file=prerun_file,
        since=co.since,
    )
    prompt_path.write_text(rendered, encoding="utf-8")
    if cadre_env.prompt_file is not None and co.since:
        if "{{SINCE_LINE}}" not in cadre_env.prompt_file.read_text(encoding="utf-8", errors="replace"):
            print(
                "cadre: ⚠ --since was given but CADRE_PROMPT_FILE has no {{SINCE_LINE}}, "
                "so reviewers get no re-review focus",
                file=sys.stderr,
            )
    return diff_sha, prompt_path


def _apply_seat_preflight(
    cadre_env: CadreEnv,
    specs: Sequence[str],
    initial_skipped: Sequence[tuple[str, str, str]],
    *,
    prompt_path: Path,
    adapter_info: Mapping[str, AdapterInfo],
    env: Mapping[str, str],
) -> tuple[list[str], list[tuple[str, str, str]], int, int]:
    """Filter specs by capability declarations, closed usage windows, and dead-model probes."""
    kept: list[str] = []
    skipped_rows: list[tuple[str, str, str]] = list(initial_skipped)
    window_skipped = 0
    dead_skipped = 0
    probe_enabled = env.get("CADRE_PROBE", "1") != "0"

    for spec in specs:
        cap_blk = capability_block(
            spec, "reviewer", info=adapter_info.get(spec), prompt=prompt_path
        )
        if cap_blk is not None:
            decl, reason = cap_blk
            skipped_rows.append((spec, decl, reason))
            print(f"  {spec}: SKIPPED by capability preflight ({decl}: {reason})")
            continue

        until = window_closed_until(cadre_env, spec)
        if until is not None:
            reason = f"usage window closed until {epoch_iso(until)}"
            skipped_rows.append((spec, "window", reason))
            window_skipped += 1
            print(f"  {spec}: SKIPPED, {reason}")
            continue

        dead_info = dead_cached(cadre_env, spec)
        dead_why = ""
        dead_until_iso = ""
        is_dead = False
        if dead_info is not None:
            is_dead = True
            dead_until_iso = epoch_iso(dead_info[0])
            dead_why = dead_info[1]
        elif probe_enabled:
            probe_out = seat_probe(cadre_env, spec, base_env=env)
            if probe_out.startswith("dead:"):
                is_dead = True
                dead_why = probe_out[len("dead:") :].strip()
                dead_until_iso = dead_record(cadre_env, spec, dead_why)
            elif probe_out.startswith("unknown:"):
                unk_why = probe_out[len("unknown:") :].strip()
                print(f"  {spec}: liveness probe could not tell ({unk_why}); dispatching")

        if is_dead:
            reason = f"model not served ({dead_why}), benched until {dead_until_iso}"
            skipped_rows.append((spec, "dead", reason))
            dead_skipped += 1
            print(f"  {spec}: SKIPPED, {reason}")
            continue

        kept.append(spec)

    return kept, skipped_rows, window_skipped, dead_skipped


def _record_skipped_events(
    cadre_env: CadreEnv,
    out_dir: Path,
    runlog: Path,
    skipped_rows: Sequence[tuple[str, str, str]],
    *,
    adapter_info: Mapping[str, AdapterInfo],
    h_sha: str,
    change_lang: str,
) -> None:
    """Append `state=skipped` completion events to `runs.jsonl` before dispatching seats."""
    for sk_spec, _gate, _reason in skipped_rows:
        sk_info = adapter_info.get(sk_spec)
        sk_asha = adapter_sha(
            spec_agent(sk_spec), cadre_env, files=sk_info.files if sk_info is not None else None
        )
        record_event(
            runlog,
            {
                "event": "complete",
                "panel": out_dir.name,
                "seat": sk_spec,
                "family": spec_family(sk_spec),
                "slug": slug(sk_spec),
                "state": "skipped",
                "rc": None,
                "secs": None,
                "bytes": 0,
                "prompt_bytes": 0,
                "v": SLOTS_SCHEMA_V,
                "prompt_sha": "",
                "adapter_sha": sk_asha,
                "harness_sha": h_sha,
                "model": "",
                "language": change_lang,
                "ts": int(time.time()),
            },
        )


def _dispatch_all_seats(
    rt: _PanelRuntime,
    reviewers: Sequence[str],
    rolls: Mapping[str, int],
    jobs: int,
) -> tuple[dict[str, str], dict[str, tuple[int, int]]]:
    """Run all seats (and any repeated rolls) sequentially or via `ThreadPoolExecutor`."""
    seat_states: dict[str, str] = {}
    rolls_done_map: dict[str, tuple[int, int]] = {}

    def _emit_parent_dispatch(spec: str, n: int) -> None:
        record_event(
            rt.runlog,
            {
                "event": "dispatch",
                "panel": rt.out_dir.name,
                "seat": spec,
                "family": spec_family(spec),
                "slug": slug(spec),
                "rolls": n,
                "language": rt.change_lang,
                "ts": int(time.time()),
            },
        )

    if jobs <= 1:
        for idx, spec in enumerate(reviewers, start=1):
            n = rolls.get(spec, 1)
            if n <= 1:
                print(f"  {spec}: started")
                res = _run_one_seat(rt, spec, str(idx))
                seat_states[spec] = res.state
                if res.log:
                    sys.stdout.write(res.log)
            else:
                print(f"  {spec}: started, {n} rolls")
                _emit_parent_dispatch(spec, n)
                roll_res = [_run_one_seat(rt, spec, f"{idx}.{k}", roll=k) for k in range(1, n + 1)]
                best, okn, log_text = _union_rolls(rt, spec, n, roll_res)
                seat_states[spec] = best
                rolls_done_map[spec] = (okn, n)
                if log_text:
                    sys.stdout.write(log_text)
        return seat_states, rolls_done_map

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        single_futs: dict[str, object] = {}
        roll_futs: dict[str, list[object]] = {}
        for idx, spec in enumerate(reviewers, start=1):
            n = rolls.get(spec, 1)
            if n <= 1:
                print(f"  {spec}: started")
                single_futs[spec] = pool.submit(_run_one_seat, rt, spec, str(idx))
            else:
                print(f"  {spec}: started, {n} rolls")
                _emit_parent_dispatch(spec, n)
                roll_futs[spec] = [
                    pool.submit(_run_one_seat, rt, spec, f"{idx}.{k}", roll=k)
                    for k in range(1, n + 1)
                ]

        for spec in reviewers:
            n = rolls.get(spec, 1)
            if n <= 1:
                res = single_futs[spec].result()  # type: ignore[union-attr]
                seat_states[spec] = res.state
                if res.log:
                    sys.stdout.write(res.log)
            else:
                r_results = [fut.result() for fut in roll_futs[spec]]  # type: ignore[union-attr]
                best, okn, log_text = _union_rolls(rt, spec, n, r_results)
                seat_states[spec] = best
                rolls_done_map[spec] = (okn, n)
                if log_text:
                    sys.stdout.write(log_text)

    return seat_states, rolls_done_map


def _run_panel(
    cadre_env: CadreEnv,
    *,
    repo: Path,
    base_rev: str,
    since_rev: str,
    out_dir: Path,
    jobs: int,
    specs: Sequence[str],
    initial_skipped: Sequence[tuple[str, str, str]],
    rolls: Mapping[str, int],
    roster_layer: str,
    roster_path: str,
    gate_notice: str,
    prerun_cmd: str,
    rebut_enabled: bool,
    adapter_info: Mapping[str, AdapterInfo],
    env: Mapping[str, str],
) -> tuple[int, list[str], list[tuple[str, str, str]]]:
    """Build synthetic checkout, run preflight/seats/rebuttal, render report & slots.tsv."""
    panel_t0 = int(time.time())
    mode = "diff" if base_rev else "target"
    runlog = out_dir / "runs.jsonl"

    if not specs and not initial_skipped:
        raise UsageError("no reviewers given")

    co = _prepare_checkout(
        cadre_env, repo, mode=mode, base_rev=base_rev, since_rev=since_rev, env=env
    )
    try:
        scrub_map = scrubbed_env(env)
        prerun_file, prerun_rc, prerun_secs = _run_prerun_stage(
            co, out_dir, prerun_cmd, scrub_map, env
        )
        diff_sha, prompt_path = _write_diff_and_prompt(
            cadre_env, co, out_dir, prerun_file, env
        )

        h_sha = harness_sha(cadre_env.root)
        p_sha = content_sha([prompt_path])
        change_lang = detect_language(co.template, co.base, "HEAD")

        reviewers, skipped_rows, window_skipped, dead_skipped = _apply_seat_preflight(
            cadre_env,
            specs,
            initial_skipped,
            prompt_path=prompt_path,
            adapter_info=adapter_info,
            env=env,
        )

        mf_ctx = ManifestContext(
            mode=mode,
            repo=repo,
            template_dir=co.template,
            out_dir=out_dir,
            real_base=co.real_base,
            real_snap=co.real_snap,
            real_since=co.real_since,
            dirty=co.dirty,
            untracked_count=co.untracked_count,
            base_tree=co.base_tree,
            since_tree=co.since_tree,
            reviewed_tree=co.reviewed_tree,
            diff_sha=diff_sha,
            reviewers=tuple(reviewers),
            rolls=rolls,
            roster_layer=roster_layer,
            roster_path=roster_path,
            change_lang=change_lang,
            prerun_file=prerun_file,
            prerun_rc=prerun_rc,
            prerun_cmd=prerun_cmd,
            prompt_path=prompt_path,
            harness_sha=h_sha,
            cadre_root=cadre_env.root,
            target_src=co.target_src,
            target_nfiles=co.target_nfiles,
            target_kb=co.target_kb,
        )
        write_manifest(mf_ctx)

        if mode == "diff":
            since_tag = f" (focus: since {co.real_since[:9]})" if co.real_since else ""
            print(
                f"reviewing {co.real_base[:9]}..{co.real_snap[:9]}{since_tag} | "
                f"{len(reviewers)} reviewer(s) | jobs={jobs}"
            )
        else:
            print(
                f"reviewing {co.target_nfiles} file(s) as they stand | "
                f"{len(reviewers)} reviewer(s) | jobs={jobs}"
            )
        nl, ns, _ = lineage_summary(reviewers)
        print(f"{nl} independent lineage(s) across {ns} seat(s)")

        _record_skipped_events(
            cadre_env,
            out_dir,
            runlog,
            skipped_rows,
            adapter_info=adapter_info,
            h_sha=h_sha,
            change_lang=change_lang,
        )

        rt = _PanelRuntime(
            cadre_env=cadre_env,
            out_dir=out_dir,
            workdir=co.workdir,
            template_dir=co.template,
            runlog=runlog,
            base=co.base,
            prompt_path=prompt_path,
            prompt_sha=p_sha,
            harness_sha=h_sha,
            change_lang=change_lang,
            adapter_info=adapter_info,
            scrub_env=scrub_map,
            max_retries=_int_env(env, "CADRE_RETRIES", 3),
            retry_base=_int_env(env, "CADRE_RETRY_WAIT", 60),
            timeout=_int_env(env, "CADRE_TIMEOUT", 900),
        )
        seat_states, rolls_done_map = _dispatch_all_seats(rt, reviewers, rolls, jobs)

        rebut_res: RebuttalResult | None = None
        if rebut_enabled:
            def _run_rebut_seat(
                sp: str, ck_idx: str, r_prompt: Path, r_sha: str, n_find: int
            ) -> tuple[str, str]:
                rr = _run_one_seat(
                    rt,
                    sp,
                    ck_idx,
                    kind="rebut",
                    rebut_prompt_path=r_prompt,
                    rebut_prompt_sha=r_sha,
                    rebut_n=n_find,
                )
                return rr.state, rr.log

            rebut_res = run_rebuttal_round(
                cadre_env,
                out_dir,
                mode=mode,
                base=co.base,
                template_dir=co.template,
                reviewers=reviewers,
                seat_states=seat_states,
                adapter_info=adapter_info,
                jobs=jobs,
                runlog=runlog,
                run_rebut_seat=_run_rebut_seat,
            )

        slot_rows = build_slot_rows(out_dir, runlog, reviewers, skipped_rows, h_sha)
        write_slots_tsv(out_dir, slot_rows)
        panel_t1 = int(time.time())

        report_path, counts = write_report_md(
            mf_ctx,
            seat_states=seat_states,
            rolls_done_map=rolls_done_map,
            skipped_rows=skipped_rows,
            gate_notice=gate_notice,
            rebut_enabled=rebut_enabled,
            rebut_res=rebut_res,
            slot_rows=slot_rows,
            runlog=runlog,
            jobs=jobs,
            panel_t0=panel_t0,
            panel_t1=panel_t1,
            prerun_secs=prerun_secs,
        )

        print()
        if skipped_rows:
            print(
                f"{counts.ok} ok, {counts.degraded} degraded, {counts.inconclusive} inconclusive, "
                f"{counts.failed} failed, {len(skipped_rows)} skipped. Report: {report_path}"
            )
        else:
            print(
                f"{counts.ok} ok, {counts.degraded} degraded, {counts.inconclusive} inconclusive, "
                f"{counts.failed} failed. Report: {report_path}"
            )

        if counts.ok + counts.degraded == 0:
            if window_skipped == 0 and dead_skipped == 0 and not reviewers and skipped_rows:
                return 0, reviewers, skipped_rows
            if window_skipped > 0 or dead_skipped > 0:
                if window_skipped > 0:
                    print(
                        f"no usable reviews; {window_skipped} reviewer(s) skipped because usage windows are closed.",
                        file=sys.stderr,
                    )
                if dead_skipped > 0:
                    print(
                        f"no usable reviews; {dead_skipped} reviewer(s) skipped because the provider does not serve their model.",
                        file=sys.stderr,
                    )
                return 1, reviewers, skipped_rows
            print("every reviewer failed. Nothing to synthesize.", file=sys.stderr)
            return 1, reviewers, skipped_rows

        return 0, reviewers, skipped_rows
    finally:
        if co.workdir.exists():
            shutil.rmtree(co.workdir, ignore_errors=True)


def cmd_review(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre review [options] [repo-or-path]`."""
    e = os.environ if env is None else env
    (cadre_env.home / "keys").mkdir(parents=True, exist_ok=True)
    (cadre_env.home / "passes.d").mkdir(parents=True, exist_ok=True)
    cadre_env.work.mkdir(parents=True, exist_ok=True)
    passes_conf = cadre_env.home / "passes.conf"
    tpl_passes = cadre_env.root / "templates" / "passes.conf"
    if not passes_conf.exists() and tpl_passes.is_file():
        shutil.copy2(tpl_passes, passes_conf)
    cadre_env.agents_d.mkdir(parents=True, exist_ok=True)

    opts = _parse_review_args(argv, e)
    want = opts.repo or "."

    if opts.full:
        if opts.base:
            raise UsageError(
                "--base and --full are opposites: --base asks for a\n"
                "     diff against a revision, --full asks for the content as it stands. Pick one."
            )
        if opts.since:
            raise UsageError(
                "--since needs a diff to narrow, and --full reviews the\n"
                "     content as it stands. Pick one."
            )
        want_path = Path(want)
        if not want_path.exists() and not want_path.is_symlink():
            raise UsageError(f"nothing to review at {os.path.realpath(os.path.abspath(want))}")
        repo = Path(os.path.realpath(os.path.abspath(want)))
    else:
        top = run_git(want, ["rev-parse", "--show-toplevel"])
        if top.returncode != 0 or not top.stdout.strip():
            raise UsageError(
                f"not inside a git repository: {os.path.realpath(os.path.abspath(want))}\n"
                f"     To review this as it stands rather than as a diff, use: cadre review --full {want}"
            )
        repo = Path(top.stdout.strip())

    # State inside target refusal (exact equality or nested).
    rp = os.path.realpath(os.path.abspath(repo))
    for vn, vv in (("CADRE_HOME", cadre_env.home), ("CADRE_WORK", cadre_env.work)):
        if is_same_or_inside(vv, repo):
            raise UsageError(
                f"{vn} ({vv}) is the target being reviewed, or sits inside it.\n"
                "     Its keys, checkouts and prior reports would be copied into the reviewers'\n"
                f"     checkout. Point {vn} somewhere outside {rp}."
            )

    selection = select_roster(opts.roster_arg or None, repo, cadre_env, env=e)
    if selection is None:
        raise _no_roster_error(cadre_env, e)
    roster_entries = parse_roster(selection.raw, selection.source)

    base = opts.base
    since = opts.since
    if opts.full:
        base = ""
    else:
        if not base:
            base = _resolve_default_base(repo)
        bp = run_git(repo, ["rev-parse", "--verify", "-q", f"{base}^{{commit}}"])
        if bp.returncode != 0 or not bp.stdout.strip():
            raise UsageError(f"base does not resolve to a commit: {base}")
        base = bp.stdout.strip()

        if since:
            since_arg = since
            sp_proc = run_git(repo, ["rev-parse", "--verify", "-q", f"{since_arg}^{{commit}}"])
            if sp_proc.returncode != 0 or not sp_proc.stdout.strip():
                raise UsageError(f"--since does not resolve to a commit: {since_arg}")
            since = sp_proc.stdout.strip()
            if run_git(repo, ["merge-base", "--is-ancestor", since, "HEAD"]).returncode != 0:
                raise UsageError(
                    f"--since {since_arg} is not an ancestor of HEAD (rebased or force-pushed?).\n"
                    "     Drop --since to review the whole change."
                )
            if run_git(repo, ["merge-base", "--is-ancestor", base, since]).returncode != 0:
                raise UsageError(
                    f"the base {base[:9]} is not an ancestor of --since {since_arg},\n"
                    f"     so {since_arg}..HEAD would include changes that are not this one (a merge from\n"
                    "     the base branch?). Drop --since to review the whole change."
                )

    has_gates = any(
        any(g.startswith("?") for g in entry.gates) for entry in roster_entries
    )
    metrics: DiffMetrics | None = None
    if not opts.full and not opts.all_seats and has_gates:
        metrics = _measure_diff_gates(repo, base)

    specs, skipped, rolls = _evaluate_roster_gates(
        roster_entries, full=opts.full, all_seats=opts.all_seats, metrics=metrics
    )
    gate_notice = "--full review: seat gates do not apply" if (opts.full and has_gates) else ""

    # Inspect all candidate specs + synth in one agentcall --inspect call.
    synth = opts.synth
    inspect_list = list(specs) + [sk[0] for sk in skipped]
    if synth and synth != "none":
        inspect_list.append(synth)
    adapter_info = inspect_adapters(cadre_env, inspect_list, env=e) if inspect_list else {}

    if synth and synth != "none":
        sa = spec_agent(synth)
        sinfo = adapter_info.get(synth)
        if sinfo is None or not sinfo.installed:
            raise UsageError(f"--synth is '{synth}' but '{sa}' is not installed")
        if sinfo.promptless:
            raise UsageError(
                f"--synth cannot be '{sa}': that adapter ignores the prompt and\n"
                "     ships its own review contract, so it cannot merge reviews."
            )
        head_specs = [sp for sp in specs if spec_agent(sp) != sa]
        tail_specs = [sp for sp in specs if spec_agent(sp) == sa]
        if tail_specs and head_specs:
            specs = [*head_specs, *tail_specs]
            moved = ", ".join(tail_specs)
            print(f"  seat order: {moved} moved last, it shares the synthesizer's account")

    if opts.full:
        short = slug(repo.name)
    else:
        short = run_git(repo, ["rev-parse", "--short", "HEAD"]).stdout.strip()

    reviews_root = cadre_env.home / "reviews"
    if opts.label:
        if _LABEL_BAD_RE.search(opts.label):
            raise UsageError("--label must be [a-zA-Z0-9_-]")
        label = opts.label
    else:
        n = 1
        label = f"review-{short}-1"
        while (reviews_root / label).exists():
            n += 1
            label = f"review-{short}-{n}"

    out = reviews_root / label
    reviews_root.mkdir(parents=True, exist_ok=True)
    claim_rc = claim_review(out, force=opts.force, env=e)
    if claim_rc != 0:
        return claim_rc

    try:
        _warn_correlations(specs, opts.jobs)

        rrc, dispatched_specs, resolved_skipped = _run_panel(
            cadre_env,
            repo=repo,
            base_rev=base,
            since_rev=since,
            out_dir=out,
            jobs=opts.jobs,
            specs=specs,
            initial_skipped=skipped,
            rolls=rolls,
            roster_layer=selection.layer,
            roster_path=str(selection.path) if selection.path is not None else "",
            gate_notice=gate_notice,
            prerun_cmd=opts.prerun,
            rebut_enabled=opts.rebut,
            adapter_info=adapter_info,
            env=e,
        )
        if rrc != 0:
            (out / ".claim").unlink(missing_ok=True)
            try:
                out.rmdir()
            except OSError:
                pass
            return rrc

        if synth and synth != "none":
            cmd_synthesize(
                cadre_env,
                out,
                synth,
                dispatched_specs,
                adapter_info=adapter_info,
                env=e,
            )

        engine_write_findings(
            out,
            synth if synth else "none",
            resolved_skipped,
            dispatched_specs,
        )

        floor_raw = e.get("CADRE_PANEL_MIN", "0")
        if floor_raw and not floor_raw.isdigit():
            (out / ".claim").unlink(missing_ok=True)
            raise UsageError(f"CADRE_PANEL_MIN must be a whole number, got '{floor_raw}'")
        floor = int(floor_raw) if floor_raw else 0
        requested = len(specs) + len(skipped)
        frc = 0
        if floor > 0:
            usable = 0
            for sp in specs:
                sl = slug(sp)
                if _nonempty(out / f"{sl}.md") or _nonempty(out / f"{sl}.md.partial"):
                    usable += 1
            if usable < floor:
                with (out / "report.md").open("a", encoding="utf-8") as rpt:
                    rpt.write(
                        f"> ⚠ **Panel below floor**: {usable} of {requested} requested seat(s) usable; "
                        f"CADRE_PANEL_MIN is {floor}. The reviews above are real; there are fewer of them "
                        "than the roster asked for.\n"
                    )
                print(
                    f"cadre: PANEL BELOW FLOOR: {usable} of {requested} requested seat(s) usable, "
                    f"floor {floor} (CADRE_PANEL_MIN). Everything on disk is intact; the panel is "
                    "thinner than you asked for. Exit 10.",
                    file=sys.stderr,
                )
                frc = 10

        (out / ".claim").unlink(missing_ok=True)
        return frc
    except BaseException:
        (out / ".claim").unlink(missing_ok=True)
        try:
            out.rmdir()
        except OSError:
            pass
        raise
