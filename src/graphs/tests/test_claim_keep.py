"""The budget of the claim check's lease read: a reopen leaves it a full call, no reopen leaves what the check has not spent."""

from __future__ import annotations

from harness.claim_check import read_budget_s


def test_a_reopen_that_took_the_whole_budget_still_gives_the_read_a_full_call():
    assert read_budget_s(True, 100.0, 103.0, 3) == 3


def test_without_a_reopen_the_read_gets_what_the_check_has_left():
    assert read_budget_s(False, 100.0, 101.0, 3) == 2.0


def test_without_a_reopen_a_spent_budget_leaves_the_read_nothing():
    assert read_budget_s(False, 100.0, 105.0, 3) == 0.0
