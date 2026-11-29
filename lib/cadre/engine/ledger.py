"""Read-only settled-decisions ledger (`cadre ledger [show|path]`).

Invariant: `cadre` NEVER writes to the ledger; it is strictly human-authored.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Sequence

from ..core.errors import UsageError
from ..core.paths import CadreEnv

LEDGER_HELP = """One finding per line:

    <id> | <disposition> | <description>

  L1 | wontfix  | timestamps are strings from neon-http, callers wrap them
  L2 | accepted | missing test for the retry path, tracked in #412

disposition is yours; cadre does not interpret it."""


def ledger_path(cadre_env: CadreEnv, *, env: Mapping[str, str] | None = None) -> Path:
    """Return the configured ledger path (`$CADRE_LEDGER` or `$CADRE_HOME/ledger`)."""
    e = os.environ if env is None else env
    override = e.get("CADRE_LEDGER", "")
    return Path(override) if override else (cadre_env.home / "ledger")


def cmd_ledger(
    cadre_env: CadreEnv,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `cadre ledger [show|path]` (strictly read-only)."""
    sub = argv[0] if argv else "show"
    lp = ledger_path(cadre_env, env=env)
    if sub == "show":
        if not lp.is_file() or lp.stat().st_size == 0:
            print(f"no ledger at {lp}")
            print()
            print(LEDGER_HELP)
            return 0
        print(lp)
        print()
        # Preserve the file verbatim as the human wrote it.
        data = lp.read_text(encoding="utf-8", errors="replace")
        print(data, end="")
        if data and not data.endswith("\n"):
            print()
        return 0
    if sub == "path":
        print(lp)
        return 0
    raise UsageError("ledger: expected 'show' or 'path'")
