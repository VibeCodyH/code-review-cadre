"""Shared core primitives for Code Review Cadre.

Seam invariant: modules in `cadre.core` must NEVER import from `cadre.engine`
or `cadre.benchmark`.
"""

from .errors import (
    BudgetExhaustedError,
    CadreError,
    ClaimActiveError,
    SecretsRefusalError,
    UsageError,
    WindowClosedError,
)
from .paths import CadreEnv, check_state_outside_target, is_inside, slug, write_atomic

__all__ = [
    "BudgetExhaustedError",
    "CadreEnv",
    "CadreError",
    "ClaimActiveError",
    "SecretsRefusalError",
    "UsageError",
    "WindowClosedError",
    "check_state_outside_target",
    "is_inside",
    "slug",
    "write_atomic",
]
