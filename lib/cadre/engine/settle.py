"""Split one review into NEW vs already-settled against the human-authored ledger.

Invariants (enforced by tests/python/test_seam.py):
- Strictly read-only: NEVER writes to the ledger or edits the review.
- Strictly live-loop only: NEVER touches the graded layer or imports benchmark modules.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Mapping, Sequence

from ..core.agent import pick_judge, scrubbed_env
from ..core.errors import UsageError
from ..core.json_extract import extract_json_slice
from ..core.paths import CadreEnv
from ..core.specs import spec_agent, spec_model
from .ledger import LEDGER_HELP, ledger_path


def cmd_settle(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre settle <review-file-or-dir> [--judge spec]`."""
    e = os.environ if env is None else env
    review_arg = ""
    judge = e.get("CADRE_JUDGE", "")

    args = list(argv)
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--judge":
            if idx + 1 >= len(args) or not args[idx + 1]:
                raise UsageError("--judge needs an agent spec")
            judge = args[idx + 1]
            idx += 2
        elif tok.startswith("-"):
            raise UsageError(f"settle: unknown option '{tok}'")
        else:
            review_arg = tok
            idx += 1

    if not review_arg:
        raise UsageError("usage: cadre settle <review-file-or-dir> [--judge spec]")

    review_path = Path(review_arg)
    if review_path.is_dir():
        review_path = review_path / "report.md"
    if not review_path.is_file() or review_path.stat().st_size == 0:
        raise UsageError(f"no review to read at {review_path}")

    lp = ledger_path(cadre_env, env=e)
    if not lp.is_file() or lp.stat().st_size == 0:
        raise UsageError(
            f"no ledger at {lp}, so there is nothing settled yet.\n\n     {LEDGER_HELP}"
        )

    if not judge:
        picked = pick_judge(cadre_env, env=e)
        judge = picked or ""
    if not judge:
        raise UsageError("settle needs a judge. Set $CADRE_JUDGE or pass --judge.")

    raw_ledger = lp.read_bytes().decode("utf-8", errors="replace")
    entry_lines = [
        line
        for line in raw_ledger.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not entry_lines:
        raise UsageError(f"{lp} has no entries, only comments.")

    settle_prompt_tpl = (cadre_env.root / "lib" / "prompts" / "settle.md").read_text(
        encoding="utf-8", errors="replace"
    )
    review_text = review_path.read_bytes().decode("utf-8", errors="replace")
    prompt_body = (
        settle_prompt_tpl
        + ("\n" if settle_prompt_tpl and not settle_prompt_tpl.endswith("\n") else "")
        + "\n===== LEDGER =====\n"
        + "\n".join(entry_lines)
        + "\n\n===== REVIEW =====\n"
        + review_text
    )

    agent = spec_agent(judge)
    model = spec_model(judge)
    print(f"matching against {len(entry_lines)} ledger entries with {judge} …")

    call_env = scrubbed_env(e)
    call_env["CADRE_AGENTS_D"] = str(cadre_env.agents_d)

    sdir = Path(tempfile.mkdtemp(prefix="cadre-settle."))
    pf_fd, pf_name = tempfile.mkstemp(prefix="cadre-settle-prompt.")
    pf_path = Path(pf_name)
    try:
        os.close(pf_fd)
        pf_path.write_text(prompt_body, encoding="utf-8")
        cmd = [str(cadre_env.root / "bin" / "agentcall"), agent]
        if model:
            cmd.extend(["-M", model])
        cmd.extend(["-d", str(sdir), "-m", "ro"])
        with pf_path.open("rb") as stdin_f:
            proc = subprocess.run(
                cmd,
                env=call_env,
                stdin=stdin_f,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
        rc = proc.returncode
        raw = proc.stdout.decode("utf-8", errors="replace")
    finally:
        shutil.rmtree(sdir, ignore_errors=True)
        pf_path.unlink(missing_ok=True)

    parsed = None
    sliced = extract_json_slice(raw)
    if sliced:
        try:
            obj = json.loads(sliced)
            if isinstance(obj, dict) and isinstance(obj.get("findings"), list):
                parsed = obj
        except ValueError:
            parsed = None

    if rc != 0 or parsed is None:
        print(
            "cadre: the judge failed or stopped early, so nothing was matched.",
            file=sys.stderr,
        )
        for line in raw.splitlines()[:5]:
            print(f"     {line}", file=sys.stderr)
        return 1

    findings = parsed["findings"]
    total = len(findings)
    new_items = [item for item in findings if isinstance(item, dict) and item.get("status") != "SETTLED"]
    settled_items = [item for item in findings if isinstance(item, dict) and item.get("status") == "SETTLED"]
    new_count = len(new_items)

    print()
    if total == 0:
        print("no findings in that review.")
        return 0

    if new_count > 0:
        print(f"NEW ({new_count} of {total}):")
        for item in new_items:
            print(f"  - {item.get('summary', '')}")
    if new_count < total:
        print()
        print(
            f"already settled ({total - new_count} of {total}), shown so you can check the match:"
        )
        for item in settled_items:
            lid = item.get("ledger_id")
            lid_str = "?" if lid is None or lid is False else str(lid)
            print(f"  - [{lid_str}] {item.get('summary', '')}")
    print()
    print(f"The review itself is unchanged at {review_path}.")
    return 0 if new_count == 0 else 1
