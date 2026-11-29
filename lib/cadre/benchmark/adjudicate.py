"""Open-track finding adjudication (`cadre adjudicate`, exact port of `lib/adjudicate.sh`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Callable, Mapping, Sequence

from ..core.agent import inspect_adapters, retry_wait, scrubbed_env
from ..core.classify import rate_limited
from ..core.errors import UsageError
from ..core.json_extract import extract_json
from ..core.paths import CadreEnv, slug, write_atomic
from ..core.specs import spec_agent, spec_model
from .passes import init_home

ADJ_UNUSABLE = {"findings": [], "unusable": True}


def adjudicate_one(
    cadre_env: CadreEnv,
    checkout: Path,
    review_path: Path,
    out_path: Path,
    agent: str,
    model: str,
    *,
    env: Mapping[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Adjudicate one review file against `checkout` (never exposing answer keys)."""
    if not review_path.is_file() or review_path.stat().st_size == 0:
        write_atomic(out_path, json.dumps(ADJ_UNUSABLE) + "\n")
        return

    e = os.environ if env is None else env
    prompt_tpl = (cadre_env.root / "lib" / "prompts" / "adjudicate.md").read_text(
        encoding="utf-8", errors="replace"
    )
    review_text = review_path.read_text(encoding="utf-8", errors="replace")
    prompt_bytes = (
        f"{prompt_tpl}\n=============== THE REVIEW ===============\n{review_text}"
    ).encode("utf-8")

    cmd = [str(cadre_env.root / "bin" / "agentcall"), agent, "-d", str(checkout), "-m", "ro"]
    if model:
        cmd.extend(["-M", model])
    call_env = scrubbed_env(e)
    call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)

    retries_raw = e.get("CADRE_RETRIES", "3")
    max_retries = int(retries_raw) if retries_raw.isdigit() and int(retries_raw) > 0 else 3
    retry_base_raw = e.get("CADRE_RETRY_WAIT", "60")
    retry_base = int(retry_base_raw) if retry_base_raw.isdigit() else 60

    attempt = 1
    raw = ""
    tmp_probe = Path(f"{out_path}.tmp")
    while True:
        proc = subprocess.run(
            cmd,
            input=prompt_bytes,
            env=call_env,
            capture_output=True,
            check=False,
        )
        raw = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
        tmp_probe.write_text(raw, encoding="utf-8")
        is_rl = rate_limited(tmp_probe)
        tmp_probe.unlink(missing_ok=True)
        if not is_rl or attempt >= max_retries:
            break
        w = retry_wait(attempt, base=retry_base)
        print(
            f"    adjudicator rate limited, waiting {w}s (attempt {attempt + 1}/{max_retries})",
            file=sys.stderr,
        )
        sleep_fn(w)
        attempt += 1

    parsed = extract_json(raw)
    if isinstance(parsed, dict) and isinstance(parsed.get("findings"), list):
        write_atomic(out_path, json.dumps(parsed) + "\n")
    else:
        Path(f"{out_path}.adj-raw").write_text(raw, encoding="utf-8")
        write_atomic(out_path, json.dumps(ADJ_UNUSABLE) + "\n")


def run_adjudication(
    cadre_env: CadreEnv,
    adjudicator: str,
    candidate: str,
    runs: int,
    only: str = "",
    *,
    env: Mapping[str, str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Adjudicate `candidate`'s runs across registered passes and write open-track report."""
    e = os.environ if env is None else env
    asl = slug(adjudicator)
    csl = slug(candidate)
    agent = spec_agent(adjudicator)
    model = spec_model(adjudicator)

    inspected = inspect_adapters(cadre_env, [adjudicator], env=e)
    info = inspected.get(adjudicator)
    if info is None or not info.installed:
        raise UsageError(f"adjudicator '{adjudicator}' but '{agent}' is not installed")

    report = cadre_env.home / f"open-{csl}-by-{asl}.md"
    lines: list[str] = [f"# Open track: {candidate}, adjudicated by {adjudicator}", ""]
    if spec_agent(adjudicator) == spec_agent(candidate):
        lines.extend(
            [
                "⚠ **The adjudicator and the candidate are the same agent.** This is a",
                "reviewer grading its own findings. Treat every number below as unusable",
                "for ranking; re-run with a different adjudicator.",
                "",
            ]
        )

    real_change = real_repo = false_n = unfal = adjudicated = unusable = passes = 0
    passes_file = cadre_env.home / "passes.conf"
    if passes_file.is_file():
        for raw_line in passes_file.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = raw_line.split("|", 4)
            label = parts[0] if parts else ""
            if not label or label.startswith("#"):
                continue
            if only and only != label:
                continue
            dir_str = parts[2] if len(parts) > 2 else ""
            checkout = Path(dir_str)
            if not checkout.is_dir():
                print(f"  {label}: checkout is gone, skipping", file=sys.stderr)
                continue

            passes += 1
            lines.extend([f"## {label}", ""])

            for n in range(1, runs + 1):
                rf = cadre_env.home / label / f"{csl}-run{n}.md"
                if not rf.is_file() or rf.stat().st_size == 0:
                    lines.append(f"- run {n}: **UNUSABLE** (no review to adjudicate)")
                    unusable += 1
                    continue

                af = cadre_env.home / label / f"{csl}-run{n}.by-{asl}.adj.json"
                if not af.is_file() or af.stat().st_size == 0:
                    print(f"  {label} run{n}: adjudicating …", file=sys.stderr)
                    adjudicate_one(
                        cadre_env, checkout, rf, af, agent, model, env=e, sleep_fn=sleep_fn
                    )

                try:
                    data = json.loads(af.read_text(encoding="utf-8", errors="replace"))
                except ValueError:
                    data = ADJ_UNUSABLE

                if data.get("unusable") is True:
                    unusable += 1
                    why = "the review was empty or truncated"
                    raw_path = Path(f"{af}.adj-raw")
                    if raw_path.is_file() and raw_path.stat().st_size > 0:
                        why = f"the adjudicator's reply did not parse, see {af.name}.adj-raw"
                    lines.append(f"- run {n}: **UNUSABLE** ({why})")
                    continue

                findings = data.get("findings") or []
                rc_n = sum(
                    1
                    for item in findings
                    if isinstance(item, dict)
                    and item.get("verdict") == "REAL"
                    and item.get("scope") == "change"
                )
                rr_n = sum(
                    1
                    for item in findings
                    if isinstance(item, dict)
                    and item.get("verdict") == "REAL"
                    and item.get("scope") != "change"
                )
                f_n = sum(
                    1
                    for item in findings
                    if isinstance(item, dict) and item.get("verdict") == "FALSE"
                )
                u_n = sum(
                    1
                    for item in findings
                    if isinstance(item, dict) and item.get("verdict") == "UNFALSIFIABLE"
                )

                real_change += rc_n
                real_repo += rr_n
                false_n += f_n
                unfal += u_n
                adjudicated += rc_n + rr_n + f_n + u_n
                lines.append(
                    f"- run {n}: **{rc_n} real** (change) · {rr_n} real (repo-wide) · {f_n} false · {u_n} unfalsifiable"
                )
                for item in findings:
                    if not isinstance(item, dict):
                        continue
                    if item.get("verdict") == "REAL" and item.get("scope") == "change":
                        sev = item.get("severity") or "?"
                        claim = item.get("claim", "")
                        ev = item.get("evidence") or "NO EVIDENCE GIVEN"
                        lines.append(f"  - {sev}: {claim}\n    ↳ {ev}")
                for item in findings:
                    if not isinstance(item, dict):
                        continue
                    if item.get("verdict") == "FALSE":
                        claim = item.get("claim", "")
                        ev = item.get("evidence") or "NO EVIDENCE GIVEN"
                        lines.append(f"  - false: {claim}\n    ↳ {ev}")
                noev = sum(
                    1
                    for item in findings
                    if isinstance(item, dict) and not (item.get("evidence") or "")
                )
                if noev > 0:
                    lines.append(
                        f"  ⚠ {noev} of these carry NO evidence and cannot be re-checked"
                    )
            lines.append("")

    if passes == 0:
        print("no passes adjudicated. Check 'cadre passes'")
        return 1

    lines.extend(
        [
            "## Totals",
            "",
            f"- real, specific to the change: **{real_change}**",
            f"- real, but true of the repo generally: {real_repo}",
            f"- false: {false_n}",
            f"- unfalsifiable: {unfal}",
            f"- adjudicated: {adjudicated} · unusable runs: {unusable}",
            "",
            "Read these together, not as a ratio. **Real-and-specific is the value**;",
            "false plus unfalsifiable is the cost of reading this reviewer. A repo-wide",
            'finding ("there are no tests") is true and carries no information about',
            "the reviewer, because every candidate can make it without reading the diff.",
            "",
            "This does NOT feed the slot recommendation. The keyed score is a floor and",
            "this is a separate measurement beside it.",
        ]
    )

    body = "\n".join(lines) + "\n"
    write_atomic(report, body)
    print(body, end="")
    print()
    print(f"saved: {report}")
    return 0


def cmd_adjudicate(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre adjudicate <candidate-spec> [runs] [pass-label]`."""
    if not argv or not argv[0]:
        raise UsageError("usage: cadre adjudicate <candidate-spec> [runs] [pass-label]")
    cand = argv[0]
    runs_str = argv[1] if len(argv) >= 2 else "2"
    only = argv[2] if len(argv) >= 3 else ""
    if not runs_str.isdigit() or int(runs_str) <= 0:
        raise UsageError(f"runs must be a whole number, got '{runs_str}'")

    e = os.environ if env is None else env
    init_home(cadre_env)
    adj = e.get("CADRE_ADJUDICATOR", "")
    if not adj:
        raise UsageError(
            "set CADRE_ADJUDICATOR to the agent that should\n"
            "     check these findings against the code. It is deliberately NOT $CADRE_JUDGE:\n"
            "     the judge only ever sees review text and a key, never the repository.\n"
            "     Pick something that is not the candidate being adjudicated."
        )
    return run_adjudication(cadre_env, adj, cand, int(runs_str), only, env=e)
