"""`cadre doctor [--probe]`: check install, adapters, and registered benchmark passes."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Mapping, Sequence

from ..core.agent import inspect_adapters, pick_judge
from ..core.git_ops import run_git
from ..core.paths import CadreEnv, is_inside
from .keys import key_is_clean, key_items, key_problems

_ONE_REVIEWER_NOTE = """
  one reviewer installed. That works, and cadre will run it.

  Worth knowing before you decide it is enough. Cadre's own scaffolding was
  reviewed by three models one at a time, and EACH of the three found a harness
  bug the other two missed. Three runs on one repo is not a sample size, but a
  single reviewer is confidently silent about what it misses, and the only
  thing that has surfaced that here is a second one from a DIFFERENT family.

  Measure it on your repo rather than take our word: run a second candidate
  through the same passes and read the per-item rows, not the totals. The
  largest public measurement points the same way, but it is someone else's
  preprint on someone else's codebase -- a direction, not your number. See
  README.md.

  A second lineage does not need a subscription, and there is a route that
  needs no API key at all:

      cadre onboard"""

_NOT_IMPLEMENTED_FOOTER = """
Not implemented yet (do not rely on them):
  - cost estimation in currency; `cadre run` prints a CALL COUNT only
  - resuming a partially-failed pass beyond "skip outputs that already exist"
  - sandboxing the agents. Scrubbing CADRE_* from their environment stops the
    key path being advertised; an agent with filesystem read can still go
    looking. `cadre run` flags a review that quotes the key verbatim."""


def _agentcall_run(cadre_env: CadreEnv, args: Sequence[str], env: Mapping[str, str]) -> str:
    call_env = dict(env)
    call_env["CADRE_ROOT"] = str(cadre_env.root)
    call_env["CADRE_HOME"] = str(cadre_env.home)
    call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)
    proc = subprocess.run(
        [str(cadre_env.root / "bin" / "agentcall"), *args],
        env=call_env,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout


def cmd_doctor(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre doctor [--probe]`. Returns 0 when healthy, 1 when any pass is broken."""
    e = os.environ if env is None else env
    probe = len(argv) >= 1 and argv[0] == "--probe"
    bad = False

    print(f"CADRE_ROOT  {cadre_env.root}")
    print(f"CADRE_HOME  {cadre_env.home}")

    path_str = e.get("PATH", "")
    for tool in ("git", "jq", "awk"):
        status = "ok" if shutil.which(tool, path=path_str) else "MISSING"
        print(f"{tool:<11s} {status}")

    judge = pick_judge(cadre_env, env=e)
    print(f"{'judge':<11s} {judge or 'NONE, set CADRE_JUDGE'}")
    print()
    print("adapters:")
    for line in _agentcall_run(cadre_env, ["--list"], e).splitlines():
        print(f"  {line}")

    if probe:
        print()
        print("probing (one call per installed CLI):")
        for line in _agentcall_run(cadre_env, ["--probe"], e).splitlines():
            print(f"  {line}")

    inspected = inspect_adapters(cadre_env, env=e)
    n_installed = sum(1 for info in inspected.values() if info.installed)
    if n_installed <= 1:
        print(_ONE_REVIEWER_NOTE)

    print()
    print("passes:")
    passes_file = cadre_env.home / "passes.conf"
    if not passes_file.is_file() or passes_file.stat().st_size == 0:
        print("  none registered. Run: cadre setup <repo-dir>")
    else:
        for raw in passes_file.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = raw.split("|", 4)
            label = parts[0] if parts else ""
            if not label or label.startswith("#"):
                continue
            dir_raw = parts[2] if len(parts) > 2 else ""
            key_raw = parts[4] if len(parts) > 4 else ""
            kf = Path(key_raw) if key_raw.startswith("/") else (cadre_env.home / key_raw)
            tgt = Path(dir_raw) if dir_raw.startswith("/") else (cadre_env.home / dir_raw)

            prefix = f"  {label:<18s} "
            if not tgt.is_dir():
                print(f"{prefix}MISSING CHECKOUT {tgt}")
                bad = True
            elif not kf.is_file():
                print(f"{prefix}MISSING KEY {kf}")
                bad = True
            elif is_inside(kf, tgt):
                print(f"{prefix}★ KEY IS INSIDE THE CHECKOUT, reviewers can read the answers")
                bad = True
            else:
                probs = key_problems(kf)
                if probs:
                    print(f"{prefix}KEY NOT GRADEABLE:")
                    for prob in probs:
                        print(f"      {prob}")
                    bad = True
                else:
                    cnt_proc = run_git(tgt, ["rev-list", "--count", "HEAD"])
                    commits = cnt_proc.stdout.strip() if cnt_proc.returncode == 0 else ""
                    if key_is_clean(kf):
                        print(f"{prefix}ok, CLEAN probe (no planted defects), {commits} commits visible")
                    else:
                        n_items = len(key_items(kf))
                        print(f"{prefix}ok, {n_items} key items, {commits} commits visible")

    print(_NOT_IMPLEMENTED_FOOTER)
    if bad:
        print()
        print("doctor: one or more passes are broken (see ★ above)")
        return 1
    return 0
