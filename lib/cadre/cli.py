"""Python CLI entrypoint for migrated `cadre` subcommands."""

from __future__ import annotations

import os
import sys
from typing import Mapping, Sequence

from .benchmark.adjudicate import cmd_adjudicate
from .benchmark.dataset import cmd_dataset
from .benchmark.doctor import cmd_doctor
from .benchmark.grade import cmd_grade, cmd_run
from .benchmark.miner import cmd_setup
from .benchmark.panel import cmd_panel
from .benchmark.passes import cmd_add_pass, cmd_make_pass
from .core.errors import CadreError, UsageError
from .core.paths import CadreEnv
from .engine.ledger import cmd_ledger
from .engine.review import cmd_review
from .engine.settle import cmd_settle
from .ops import (
    cmd_agents,
    cmd_lock,
    cmd_onboard,
    cmd_passes,
    cmd_preflight,
    cmd_receipts,
    cmd_seats,
    cmd_selfcheck,
)

# Commands owned by the Python CLI driver (strangler-routed from bin/cadre).
PYTHON_COMMANDS = frozenset(
    {
        "passes",
        "agents",
        "preflight",
        "lock",
        "selfcheck",
        "doctor",
        "onboard",
        "ledger",
        "receipts",
        "seats",
        "setup",
        "make-pass",
        "add-pass",
        "run",
        "grade",
        "adjudicate",
        "panel",
        "dataset",
        "review",
        "settle",
    }
)


def dispatch_cli(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Dispatch one Cadre subcommand and return its process exit code."""
    if not argv:
        raise UsageError("missing command")
    cmd, rest = argv[0], list(argv[1:])
    e = os.environ if env is None else env
    cadre_env = CadreEnv.from_env(e)

    if cmd == "passes":
        return cmd_passes(cadre_env, rest)
    if cmd == "agents":
        return cmd_agents(cadre_env, rest, env=e)
    if cmd == "preflight":
        return cmd_preflight(cadre_env, rest, env=e)
    if cmd == "lock":
        return cmd_lock(cadre_env, rest)
    if cmd == "selfcheck":
        return cmd_selfcheck(cadre_env, rest)
    if cmd == "doctor":
        return cmd_doctor(cadre_env, rest, env=e)
    if cmd == "onboard":
        return cmd_onboard(cadre_env, rest, env=e)
    if cmd == "ledger":
        return cmd_ledger(cadre_env, rest, env=e)
    if cmd == "receipts":
        return cmd_receipts(cadre_env, rest)
    if cmd == "seats":
        return cmd_seats(cadre_env, rest)
    if cmd == "setup":
        return cmd_setup(cadre_env, rest, env=e)
    if cmd == "make-pass":
        return cmd_make_pass(cadre_env, rest, env=e)
    if cmd == "add-pass":
        return cmd_add_pass(cadre_env, rest)
    if cmd == "run":
        return cmd_run(cadre_env, rest, env=e)
    if cmd == "grade":
        return cmd_grade(cadre_env, rest, env=e)
    if cmd == "adjudicate":
        return cmd_adjudicate(cadre_env, rest, env=e)
    if cmd == "panel":
        return cmd_panel(cadre_env, rest)
    if cmd == "dataset":
        return cmd_dataset(cadre_env, rest)
    if cmd == "review":
        return cmd_review(cadre_env, rest, env=e)
    if cmd == "settle":
        return cmd_settle(cadre_env, rest, env=e)
    raise UsageError(f"unknown command '{cmd}'")


def main(argv: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    try:
        return dispatch_cli(args)
    except CadreError as exc:
        print(f"cadre: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
