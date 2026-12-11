"""The time budgets of one claim check: the connection open has a bound of its own, and the lease read after a reopen has a full call."""

from __future__ import annotations

__all__ = ["OPEN_CALL_S", "read_budget_s"]

# The bound on opening the check's connection, apart from the read's `phase_pick.CHECK_CALL_S`.
OPEN_CALL_S = 3


def read_budget_s(reopened: bool, started: float, now: float, call_s: float) -> float:
    """Seconds the lease read may use: all of `call_s` after a reopen, else what is left of it since `started`."""
    if reopened:
        return call_s
    return max(0.0, call_s - (now - started))
