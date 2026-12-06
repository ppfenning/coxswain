"""The block of what earlier review rounds ordered, and the rule that keeps it standing."""

from __future__ import annotations

from graphs.delivery.prior_rulings import OVERRULE_RULE, Ruling, operator_rulings, prior_rulings_block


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


def test_the_operator_lines_follow_the_rounds_and_share_the_one_rule() -> None:
    assert prior_rulings_block((Ruling(7, ("drop the refund",)),), ("Operator ruling: keep main's fixture ",)) == (
        f"round 7 ordered: drop the refund\nOperator ruling: keep main's fixture\n{OVERRULE_RULE}"
    )
    assert prior_rulings_block((), ("Operator ruling: x",)) == f"Operator ruling: x\n{OVERRULE_RULE}"
    assert prior_rulings_block((Ruling(1, ()),), ("  ",)) == ""


def test_only_the_note_lines_that_begin_operator_and_name_a_ruling_are_operator_rulings() -> None:
    note = "Fix it.\n  Operator round-3 ruling: files outside the goal stay byte-equal\nthe operator ruled\nOperator note"
    assert operator_rulings(note) == ("Operator round-3 ruling: files outside the goal stay byte-equal",)
    assert operator_rulings("") == ()
