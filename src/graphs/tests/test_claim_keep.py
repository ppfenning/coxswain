"""The claim check's verdict: keep or lose after a check the store did not answer, from literal inputs."""

from __future__ import annotations

from harness.claim_check import claim_verdict


def test_a_deadline_with_the_margin_left_keeps_the_claim() -> None:
    assert claim_verdict(1040.0, 1000.0, 60, 12, "deadline") == "keep"


def test_a_deadline_with_the_margin_gone_loses_the_claim() -> None:
    assert claim_verdict(1048.0, 1000.0, 60, 12, "deadline") == "lose"


def test_another_holder_loses_the_claim_with_the_whole_margin_left() -> None:
    assert claim_verdict(1000.0, 1000.0, 60, 12, "other_holder") == "lose"


def test_a_store_error_follows_the_same_margin_rule_as_a_deadline() -> None:
    assert claim_verdict(1040.0, 1000.0, 60, 12, "error") == "keep"
    assert claim_verdict(1048.0, 1000.0, 60, 12, "error") == "lose"
