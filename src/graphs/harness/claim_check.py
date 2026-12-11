"""The rules that keep a claim through a check the store did not answer."""

from __future__ import annotations

__all__ = ["keeps_claim", "read_budget_s"]


def keeps_claim(now: float, seen_at: float, left_s: int, margin_s: int) -> bool:
    """Whether the lease read at `seen_at` (seconds on one monotonic clock) still has more than `margin_s` left at `now`."""
    return seen_at + left_s - now > margin_s


def read_budget_s(reopened: bool, started: float, now: float, call_s: float) -> float:
    """Seconds the lease read may take. A reopen has its own bound, so the read after it gets a full call, not what the open left."""
    return call_s if reopened else max(0.0, call_s - (now - started))
