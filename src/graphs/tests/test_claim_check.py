"""The claim check's read budget: a reopen that used the whole open bound leaves the lease read a full call."""

from __future__ import annotations

from harness.claim_check import OPEN_CALL_S, read_budget_s


def test_a_reopen_that_took_the_whole_open_bound_leaves_the_read_a_full_call() -> None:
    assert read_budget_s(True, 0.0, float(OPEN_CALL_S), 3) == 3


def test_an_open_connection_leaves_the_read_the_remainder() -> None:
    assert read_budget_s(False, 10.0, 11.0, 3) == 2


def test_an_open_connection_past_the_budget_leaves_the_read_nothing() -> None:
    assert read_budget_s(False, 0.0, 5.0, 3) == 0.0


def test_a_reopen_past_the_budget_still_leaves_the_read_a_full_call() -> None:
    assert read_budget_s(True, 0.0, 5.0, 3) == 3
