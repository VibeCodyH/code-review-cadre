"""Typed exceptions carrying Cadre's documented CLI exit codes."""

from __future__ import annotations


class CadreError(Exception):
    """Base error with an explicit CLI exit code."""

    exit_code: int = 1

    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class UsageError(CadreError):
    """Configuration, argument, or precondition error (exit 2)."""

    exit_code = 2


class SecretsRefusalError(CadreError):
    """Secrets preflight refused the checkout (exit 3)."""

    exit_code = 3


class BudgetExhaustedError(CadreError):
    """Provider reported an exhausted account budget (exit 4)."""

    exit_code = 4


class WindowClosedError(CadreError):
    """Provider reported a closed usage window with a reset time (exit 6)."""

    exit_code = 6


class ClaimActiveError(CadreError):
    """Another live review holds the target output directory claim (exit 8)."""

    exit_code = 8
