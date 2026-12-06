"""The block of what earlier review rounds ordered, and the rule that keeps it standing."""

from __future__ import annotations

from graphs.delivery.prior_rulings import OVERRULE_RULE, Ruling, prior_rulings_block


def test_no_rulings_make_an_empty_block() -> None:
    assert prior_rulings_block(()) == ""


def test_two_rulings_make_two_lines_then_the_rule() -> None:
    rulings = (Ruling(1, ("a.py: one", "two")), Ruling(2, ("b.py: three",)))
    assert prior_rulings_block(rulings) == (
        "round 1 ordered: a.py: one; two\n"
        "round 2 ordered: b.py: three\n"
        f"{OVERRULE_RULE}"
    )


def test_a_round_that_ordered_nothing_prints_no_line_and_alone_makes_no_block() -> None:
    assert prior_rulings_block((Ruling(1, ()), Ruling(2, ("b.py: three",)))) == (
        f"round 2 ordered: b.py: three\n{OVERRULE_RULE}"
    )
    assert prior_rulings_block((Ruling(1, ()),)) == ""
