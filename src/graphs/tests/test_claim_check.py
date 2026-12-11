"""The claim check's keep rule: a check the store did not answer holds the claim while the last lease read has margin."""

from __future__ import annotations

from harness.claim_check import keeps_claim


def test_a_deadline_with_margin_left_keeps_the_claim() -> None:
    assert keeps_claim(1040.0, 1000.0, 60, 12) is True


def test_a_deadline_with_the_margin_gone_loses_the_claim() -> None:
    assert keeps_claim(1048.0, 1000.0, 60, 12) is False
