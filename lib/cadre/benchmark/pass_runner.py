"""Single-pass benchmark runner (exact Python port of `lib/run-pass.sh`)."""

from __future__ import annotations

import locale
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Mapping, Sequence

from ..core.agent import (
    capability_block,
    inspect_adapters,
    retry_wait,
    scrubbed_env,
)
from ..core.classify import (
    classify_run,
    failure_kind,
    failure_phrase,
    provider_window_closed,
    quota_exhausted,
    rate_limited,
)
from ..core.errors import CadreError, UsageError
from ..core.git_ops import detect_language, run_git, secrets_preflight
from ..core.hashing import (
    adapter_sha,
    check_lock,
    content_sha,
    harness_sha,
    lock_receipt,
)
from ..core.paths import CadreEnv, is_same_or_inside, slug
from ..core.prompts import render_review_prompt
from ..core.records import SLOTS_SCHEMA_V, meta_field, meta_num, record_event
from ..core.specs import spec_agent, spec_family, spec_model


def _set_collate() -> None:
    try:
        locale.setlocale(locale.LC_COLLATE, "")
    except locale.Error:
        pass


def run_pass(
    cadre_env: CadreEnv,
    label: str,
    sha: str,
    runs: int,
    reviewers: Sequence[str],
    *,
    checkout: Path | str,
    base: str = "HEAD~1",
    env: Mapping[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Collect `runs` reviews per reviewer on one benchmark pass.

    Returns Cadre's exact documented exit codes: 0, 2 (UsageError), 3 (SecretsRefusalError),
    4 (no usable runs), 6 (usage window closed), 7 (all runs no-output), 9 (all misconfigured).
    """
    if not reviewers:
        raise UsageError("no reviewers given")
    for r in reviewers:
        if "?" in r:
            raise UsageError(
                "seat gates are for 'cadre review'; a graded pass needs every seat present"
            )

    e = os.environ if env is None else env
    _set_collate()
    try:
        problems = check_lock(cadre_env)
    except (OSError, ValueError, KeyError) as exc:
        raise UsageError(f"input lock check failed before dispatch: {exc}") from exc
    if problems:
        for problem in problems:
            print(f"cadre: {problem}", file=sys.stderr)
        print(
            "Review the changes, then run cadre lock --update with the same environment.",
            file=sys.stderr,
        )
        raise UsageError("input lock check failed before dispatch")

    pass_lock_sha = content_sha([cadre_env.lock_file])
    if not pass_lock_sha:
        raise UsageError("cannot fingerprint the input lock")

    chk = Path(checkout)
    out = cadre_env.home / label
    runlog = out / "runs.jsonl"

    out_canon = os.path.realpath(os.path.abspath(out))
    chk_canon = os.path.realpath(os.path.abspath(chk))
    if out_canon == chk_canon:
        raise UsageError(f"output dir is the reviewed checkout ({out}). Pick a different <label>")
    if is_same_or_inside(out, chk):
        raise UsageError("output dir is inside the reviewed checkout. Pick a different <label>")
    if is_same_or_inside(chk, out):
        raise UsageError(f"the checkout is inside the output dir ({out}). Pick a different <label>")

    out.mkdir(parents=True, exist_ok=True)

    if is_same_or_inside(chk, cadre_env.home):
        raise UsageError(
            f"the checkout is inside CADRE_HOME ({chk}).\n"
            "     The agent could reach the answer keys by relative path from its own cwd.\n"
            "     Re-create the pass with 'cadre make-pass', which puts checkouts under\n"
            f"     $CADRE_WORK ({cadre_env.work}), a separate tree."
        )

    have_proc = run_git(chk, ["rev-parse", "--short", "HEAD"])
    if have_proc.returncode != 0 or not have_proc.stdout.strip():
        raise UsageError(f"not a git checkout: {chk}")
    have = have_proc.stdout.strip()
    if not sha.startswith(have):
        raise UsageError(f"{chk} is at {have}, not {sha}")

    target_proc = run_git(chk, ["rev-parse", "HEAD"])
    target_sha = target_proc.stdout.strip() if target_proc.returncode == 0 else ""
    if not target_sha:
        raise UsageError(f"cannot resolve HEAD of {chk}")

    secrets_preflight(chk, allow_secrets=(e.get("CADRE_ALLOW_SECRETS") == "1"))

    prompt_path = out / "prompt.txt"
    h_sha = harness_sha(cadre_env.root)
    change_lang = detect_language(chk, base, "HEAD")

    if cadre_env.prompt_file is not None:
        try:
            shutil.copyfile(cadre_env.prompt_file, prompt_path)
        except OSError as exc:
            raise UsageError("cannot copy the locked review prompt") from exc
    else:
        try:
            rendered = render_review_prompt(
                cadre_env.root / "lib" / "prompts" / "review.md",
                base,
                chk,
                stack=e.get("CADRE_STACK", ""),
                test_cmd=e.get("CADRE_TEST_CMD") or None,
            )
            prompt_path.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            raise UsageError("cannot render the locked review prompt") from exc

    print(f"pass {label} @ {sha[:9]} | reviewers: {' '.join(reviewers)} | {runs} run(s)")

    inspected = inspect_adapters(cadre_env, list(reviewers), env=e)
    retries_raw = e.get("CADRE_RETRIES", "3")
    max_retries = int(retries_raw) if retries_raw.isdigit() and int(retries_raw) > 0 else 3
    retry_base_raw = e.get("CADRE_RETRY_WAIT", "60")
    retry_base = int(retry_base_raw) if retry_base_raw.isdigit() else 60
    timeout_raw = e.get("CADRE_TIMEOUT", "900")
    timeout_val = int(timeout_raw) if timeout_raw.isdigit() else 900

    ok_runs = 0
    bad_runs = 0
    no_output_runs = 0
    misconfigured_runs = 0
    dead_agents: list[str] = []
    windows: list[str] = []
    windows_reset = False

    for r in reviewers:
        agent = spec_agent(r)
        model = spec_model(r)
        info = inspected.get(r)
        if info is None or not info.installed:
            print(f"  {r}: NOT INSTALLED, {runs} requested run(s) produced nothing")
            bad_runs += runs
            misconfigured_runs += runs
            dead_agents.append(f"  {r}: not installed\n")
            continue

        block = capability_block(r, "reviewer", info=info, prompt=prompt_path)
        if block is not None:
            pdecl, preason = block
            print(f"  {r}: SKIPPED by capability preflight ({pdecl}: {preason})")
            bad_runs += runs
            dead_agents.append(f"  {r}: capability preflight ({pdecl}: {preason})\n")
            continue

        budget = False
        window = False
        r_slug = slug(r)
        r_fam = spec_family(r)

        for n in range(1, runs + 1):
            f = out / f"{r_slug}-run{n}.md"
            if f.is_file() and f.stat().st_size > 0:
                print(f"  {r} run{n}: already have it, skipping")
                ok_runs += 1
                continue

            if content_sha([cadre_env.lock_file]) != pass_lock_sha:
                raise UsageError(
                    "input lock changed during the pass; start a new pass with the new inputs"
                )
            try:
                run_problems = check_lock(cadre_env)
                if run_problems:
                    for problem in run_problems:
                        print(f"cadre: {problem}", file=sys.stderr)
                    print(
                        "Review the changes, then run cadre lock --update with the same environment.",
                        file=sys.stderr,
                    )
                    raise UsageError(f"input lock check failed before {r} run{n}")
                rec = lock_receipt(cadre_env, agent)
            except (OSError, ValueError, KeyError) as exc:
                raise UsageError(f"input lock check failed before {r} run{n}: {exc}") from exc

            lock_sha = rec["lock_sha"]
            lock_adapter_sha = rec["lock_adapter_sha"]
            lock_prompt_sha = rec["lock_prompt_sha"]
            run_adapter_sha = adapter_sha(agent, cadre_env)
            prompt_source = (
                cadre_env.prompt_file
                if cadre_env.prompt_file is not None
                else (cadre_env.root / "lib" / "prompts" / "review.md")
            )
            prompt_source_sha = content_sha([prompt_source])
            if run_adapter_sha != lock_adapter_sha or prompt_source_sha != lock_prompt_sha:
                raise UsageError(f"input hashes changed after the lock check for {r}")

            invalid_marker = Path(f"{f}.invalid.json")
            if invalid_marker.exists():
                invalid_archive = Path(
                    tempfile.mkdtemp(prefix=f"{f.name}.invalidated.", dir=out)
                )
                for prior in (f, Path(f"{f}.failed"), Path(f"{f}.inconclusive"), Path(f"{f}.partial")):
                    if prior.exists():
                        shutil.copy2(prior, invalid_archive / prior.name)
                shutil.move(str(invalid_marker), str(invalid_archive / invalid_marker.name))
                print(
                    f"  {r} run{n}: prior invalid assertion and artifacts archived in {invalid_archive.name}"
                )

            print(f"  {r} run{n} ...")
            start_ts = int(time.time())
            if info.promptless:
                prompt_bytes = 0
                prompt_sha = ""
            else:
                prompt_bytes = prompt_path.stat().st_size if prompt_path.is_file() else 0
                prompt_sha = content_sha([prompt_path])

            record_event(
                runlog,
                {
                    "event": "dispatch",
                    "pass": label,
                    "seat": r,
                    "family": r_fam,
                    "slug": r_slug,
                    "run": n,
                    "lock_sha": lock_sha,
                    "lock_adapter_sha": lock_adapter_sha,
                    "lock_prompt_sha": lock_prompt_sha,
                    "target_sha": target_sha,
                    "prompt_bytes": prompt_bytes,
                    "language": change_lang,
                    "ts": start_ts,
                },
            )

            Path(f"{f}.failed").unlink(missing_ok=True)
            Path(f"{f}.inconclusive").unlink(missing_ok=True)

            part = Path(f"{f}.part")
            part_meta = Path(f"{f}.part.meta")
            attempt = 1
            rc = 0
            while True:
                part.unlink(missing_ok=True)
                part_meta.unlink(missing_ok=True)
                metad = Path(tempfile.mkdtemp(prefix="cadre-meta-"))
                meta_file = metad / "state"
                try:
                    cmd = [
                        str(cadre_env.root / "bin" / "agentcall"),
                        agent,
                        "-d",
                        str(chk),
                        "-m",
                        "ro",
                    ]
                    if model:
                        cmd.extend(["-M", model])
                    call_env = scrubbed_env(e)
                    call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)
                    call_env["CADRE_PASS_BASE"] = base
                    call_env["CADRE_RUN_META"] = str(meta_file)
                    with prompt_path.open("rb") as in_fh, part.open("wb") as out_fh:
                        proc = subprocess.run(
                            cmd,
                            env=call_env,
                            stdin=in_fh,
                            stdout=out_fh,
                            stderr=subprocess.STDOUT,
                            check=False,
                        )
                    rc = proc.returncode
                    if meta_file.is_file() and meta_file.stat().st_size > 0:
                        shutil.move(str(meta_file), str(part_meta))
                finally:
                    shutil.rmtree(metad, ignore_errors=True)

                if classify_run(part, rc) != "failed":
                    break
                if provider_window_closed(part):
                    window = True
                    break
                if quota_exhausted(part):
                    budget = True
                    break
                if not rate_limited(part):
                    break
                if attempt >= max_retries:
                    banner = f"DID NOT COMPLETE, rate limited, gave up after {attempt} attempts.\n"
                    part.write_bytes(banner.encode("utf-8") + part.read_bytes())
                    break
                w = retry_wait(attempt, base=retry_base)
                print(
                    f"    rate limited, waiting {w}s then retrying {r} (attempt {attempt + 1}/{max_retries})"
                )
                sleep_fn(w)
                attempt += 1

            took = max(0, int(time.time()) - start_ts)
            state = classify_run(part, rc)
            if state == "ok":
                shutil.move(str(part), str(f))
                Path(f"{f}.partial").unlink(missing_ok=True)
                ok_runs += 1
                print(f"    {f.stat().st_size} bytes in {took}s")
            elif state == "degraded":
                dest_part = Path(f"{f}.partial")
                shutil.move(str(part), str(dest_part))
                bad_runs += 1
                print(
                    f"    DEGRADED after {took}s, stopped early, kept as {dest_part.name}, not scored"
                )
            elif state == "inconclusive":
                dest_inc = Path(f"{f}.inconclusive")
                shutil.move(str(part), str(dest_inc))
                bad_runs += 1
                print(
                    f"    INCONCLUSIVE after {took}s, returned text but no review, kept as {dest_inc.name}, not scored"
                )
            else:
                dest_fail = Path(f"{f}.failed")
                shutil.move(str(part), str(dest_fail))
                bad_runs += 1
                fk = failure_kind(dest_fail, rc)
                if fk == "no-output":
                    no_output_runs += 1
                elif fk == "misconfigured":
                    misconfigured_runs += 1
                phrase = failure_phrase(dest_fail, rc, took, timeout=timeout_val)
                print(f"    {phrase}, kept as {dest_fail.name}, not counted as a run")

            art = None
            for cand in (f, Path(f"{f}.partial"), Path(f"{f}.inconclusive"), Path(f"{f}.failed")):
                if cand.is_file() and cand.stat().st_size > 0:
                    art = cand
                    break
            run_bytes = art.stat().st_size if art is not None else 0

            record_event(
                runlog,
                {
                    "event": "complete",
                    "pass": label,
                    "seat": r,
                    "family": r_fam,
                    "slug": r_slug,
                    "run": n,
                    "state": state,
                    "rc": rc,
                    "secs": took,
                    "bytes": run_bytes,
                    "prompt_bytes": prompt_bytes,
                    "attempts": attempt,
                    "v": SLOTS_SCHEMA_V,
                    "prompt_sha": prompt_sha,
                    "adapter_sha": run_adapter_sha,
                    "harness_sha": h_sha,
                    "lock_sha": lock_sha,
                    "lock_adapter_sha": lock_adapter_sha,
                    "prompt_source_sha": prompt_source_sha,
                    "lock_prompt_sha": lock_prompt_sha,
                    "target_sha": target_sha,
                    "model": meta_field(part_meta, "model"),
                    "adapter_note": meta_field(part_meta, "note"),
                    "adapter_attempts": meta_num(part_meta, "attempts"),
                    "finish_reason": meta_field(part_meta, "finish"),
                    "completion_tokens": meta_num(part_meta, "completion_tokens"),
                    "output_cap": meta_num(part_meta, "output_cap"),
                    "language": change_lang,
                    "ts": int(time.time()),
                },
            )
            part_meta.unlink(missing_ok=True)

            if budget:
                bad_runs += runs - n
                fail_f = Path(f"{f}.failed")
                snippet = (
                    fail_f.read_bytes()[:200].decode("utf-8", errors="replace").replace("\n", " ")
                    if fail_f.is_file()
                    else ""
                )
                dead_agents.append(f"  {r}: out of budget after run{n} -- {snippet}\n")
                print(f"    ⛔ {r} is OUT OF BUDGET, not a rate limit. Skipping its remaining run(s).")
                print(
                    f"cadre: {r} refused for budget reasons on pass {label}, not retrying it",
                    file=sys.stderr,
                )
                break

            if window:
                bad_runs += runs - n
                fail_f = Path(f"{f}.failed")
                raw_fail = fail_f.read_bytes().decode("utf-8", errors="replace") if fail_f.is_file() else ""
                snippet = raw_fail[:200].replace("\n", " ")
                windows.append(f"  {r}: usage window closed after run{n} -- {snippet}\n")
                if "reset" in raw_fail.lower():
                    windows_reset = True
                print(f"    ⏸ {r}'s usage window is CLOSED, not a rate limit and not a budget.")
                print(
                    f"cadre: {r} hit a provider usage window on pass {label}. Waiting clears it; the refusal is quoted above.",
                    file=sys.stderr,
                )
                break

            st_proc = run_git(chk, ["status", "--porcelain"])
            if st_proc.returncode == 0 and st_proc.stdout.strip():
                print(f"    ⚠ {r} modified the checkout. Restoring it so later runs see the same tree:")
                for sline in st_proc.stdout.splitlines()[:5]:
                    print(f"      {sline}")
                run_git(chk, ["reset", "--hard", "--quiet"])
                run_git(chk, ["clean", "-fdq"])

    print(f"done. Outputs in {out}")
    print(f"  {ok_runs} usable, {bad_runs} not usable, of {ok_runs + bad_runs} requested run(s)")

    if ok_runs == 0 and bad_runs > 0:
        if misconfigured_runs == bad_runs:
            print(
                f"cadre: pass '{label}' measured NOTHING because the seat is MISCONFIGURED on this box.",
                file=sys.stderr,
            )
            if dead_agents:
                print("".join(dead_agents), end="", file=sys.stderr)
            print(
                "The reviewer was never called, so this is not evidence about it. Fix the roster",
                file=sys.stderr,
            )
            print(
                "entry or the install and re-run; nothing here scores the candidate either way.",
                file=sys.stderr,
            )
            return 9

        if windows and misconfigured_runs == 0:
            print(
                f"cadre: pass '{label}' measured NOTHING because a provider usage window closed.",
                file=sys.stderr,
            )
            print("".join(windows), end="", file=sys.stderr)
            print(
                "Nothing is wrong with the tool, the key, or the candidate, and nothing",
                file=sys.stderr,
            )
            print("already on disk was lost.", file=sys.stderr)
            if windows_reset:
                print("Resume after the reset time quoted above.", file=sys.stderr)
            else:
                print(
                    "This refusal does not state its reset; check the provider's usage",
                    file=sys.stderr,
                )
                print("page for when the window reopens, then resume.", file=sys.stderr)
            return 6

        if no_output_runs == bad_runs:
            print(
                f"cadre: pass '{label}' measured NOTHING and every run came back EMPTY.",
                file=sys.stderr,
            )
            print(
                f"{bad_runs} of {bad_runs} requested run(s) returned no content at all. That is",
                file=sys.stderr,
            )
            print(
                "evidence about the PROVIDER, not about the candidate: a model answering",
                file=sys.stderr,
            )
            print(
                "normally does not return zero bytes to every seat. Check the endpoint is up -- a",
                file=sys.stderr,
            )
            print(
                "trivial prompt against the same route answers instantly when it is -- then",
                file=sys.stderr,
            )
            print("re-run. Nothing here scores the candidate either way.", file=sys.stderr)
            return 7

        print(
            f"cadre: NO usable review on pass '{label}'. {bad_runs} requested run(s), none produced one.",
            file=sys.stderr,
        )
        if dead_agents:
            print("".join(dead_agents), end="", file=sys.stderr)
        print(
            "This is a failed measurement, not a result. Nothing here should be scored.",
            file=sys.stderr,
        )
        return 4

    return 0


def _main(argv: Sequence[str] | None = None) -> int:
    from ..core.errors import CadreError

    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 4:
        print(
            "usage: python3 -m cadre.benchmark.pass_runner <label> <sha> <runs> <agent-spec ...>",
            file=sys.stderr,
        )
        return 2
    label, sha, runs_s, *reviewers = args
    if not runs_s.isdigit() or int(runs_s) <= 0:
        print("cadre: runs must be a positive integer", file=sys.stderr)
        return 2
    try:
        cadre_env = CadreEnv.from_env(os.environ)
        checkout = (
            os.environ.get("CADRE_PASS_DIR")
            or os.environ.get("CADRE_CHECKOUT")
            or str(cadre_env.work / label)
        )
        base = os.environ.get("CADRE_PASS_BASE") or "HEAD~1"
        return run_pass(
            cadre_env,
            label,
            sha,
            int(runs_s),
            reviewers,
            checkout=checkout,
            base=base,
            env=os.environ,
        )
    except CadreError as exc:
        print(f"cadre: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(_main())
