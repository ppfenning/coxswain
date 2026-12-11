"""The rule that keeps a claim through a check the store did not answer."""

from __future__ import annotations

from typing import Literal

__all__ = ["StoreAnswer", "claim_verdict", "keeps_claim"]

StoreAnswer = Literal["deadline", "error", "other_holder"]


def keeps_claim(now: float, seen_at: float, left_s: int, margin_s: int) -> bool:
    """Whether the lease read at `seen_at` (seconds on one monotonic clock) still has more than `margin_s` left at `now`."""
    return seen_at + left_s - now > margin_s


def claim_verdict(now: float, seen_at: float, left_s: int, margin_s: int, store_answer: StoreAnswer) -> Literal["keep", "lose"]:
    """Keep or lose the claim after a check. Another holder loses it whatever the margin; a deadline or a store's error keeps it while `keeps_claim`."""
    if store_answer == "other_holder":
        return "lose"
    return "keep" if keeps_claim(now, seen_at, left_s, margin_s) else "lose"
