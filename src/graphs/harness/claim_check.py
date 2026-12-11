"""The rules that keep a claim through a check the store did not answer."""

from __future__ import annotations

__all__ = ["keeps_claim"]


def keeps_claim(now: float, seen_at: float, left_s: int, margin_s: int) -> bool:
    """Whether the lease read at `seen_at` (seconds on one monotonic clock) still has more than `margin_s` left at `now`."""
    return seen_at + left_s - now > margin_s
