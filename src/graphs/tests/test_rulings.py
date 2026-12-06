"""The rulings block a revision phase's review reads: literal inputs, no doubles."""

from __future__ import annotations

from harness.rulings import (
    is_revision_phase,
    operator_rulings,
    ordered_edits,
    phase_rulings,
    review_rulings,
    ruling_block,
)

RULE = "an edit an earlier ruling ordered, or a removal it ordered, is not reversed unless this round explicitly overrules it"
ROUNDS = [
    {"round": 1, "revision": {"ordered": ["a.py: drop the cache", "b.py: remove the retry shim"]}},
    {"round": 2, "revision": {"title": "no ordered key"}},
    {"round": 3, "revision": "not a mapping"},
]
NOTES = "Built the cache.\nOperator ruling: keep the shim removed.\nOperator said nothing.\n  Operator ruling two: no retries."


def test_a_revision_phase_is_one_whose_id_starts_revise_or_fix() -> None:
    assert [is_revision_phase(p) for p in ("revise-1", "fix-2", "p1-core", "", "revised")] == [True, True, False, False, False]


def test_only_note_lines_that_begin_operator_and_contain_ruling_are_rulings() -> None:
    assert operator_rulings(NOTES) == ["Operator ruling: keep the shim removed.", "Operator ruling two: no retries."]


def test_the_operator_ruling_field_is_read_too_and_blank_is_not() -> None:
    assert operator_rulings("", "keep it") == ["keep it"]
    assert operator_rulings("", "  ") == []
    assert operator_rulings("", None) == []


def test_the_rounds_reduce_to_one_line_per_ordered_edit() -> None:
    assert ordered_edits(ROUNDS) == [
        "round 1 ordered: a.py: drop the cache",
        "round 1 ordered: b.py: remove the retry shim",
    ]
    assert ordered_edits([]) == []


def test_no_edit_and_no_ruling_is_an_empty_block() -> None:
    assert ruling_block([], []) == ""


def test_the_block_has_each_line_then_the_rule() -> None:
    lines = ruling_block(["round 1 ordered: x"], ["Operator ruling: y"]).splitlines()
    assert "round 1 ordered: x" in lines
    assert "Operator ruling: y" in lines
    assert RULE in lines[-1]
    assert lines[-1].endswith("naming the ruling and why.")


def test_an_ordinary_phase_gets_no_block_whatever_it_is_given() -> None:
    assert phase_rulings("p1-core", ROUNDS, [{"body": NOTES}]) == ""


def test_a_revision_phase_gets_the_rounds_edits_and_the_task_rulings_once_each() -> None:
    task = {"body": NOTES, "operator_ruling": "Operator ruling: keep the shim removed."}
    block = phase_rulings("revise-2", ROUNDS, [task, {"body": "Operator ruling: keep the shim removed."}])
    assert block.count("Operator ruling: keep the shim removed.") == 1
    assert "round 1 ordered: b.py: remove the retry shim" in block
    assert "Operator ruling two: no retries." in block


def test_the_initiative_review_gets_the_operator_rulings_and_no_round_lines() -> None:
    block = review_rulings("", True, ROUNDS, [{"body": NOTES}])
    assert "Operator ruling: keep the shim removed." in block and "ordered:" not in block
    assert review_rulings("", True, ROUNDS, [{"body": "no note"}]) == ""


def test_a_whole_initiative_flag_is_not_needed_for_an_ordinary_phase_to_stay_empty() -> None:
    assert review_rulings("p1-core", False, ROUNDS, [{"body": NOTES}]) == ""
    assert "round 1 ordered: a.py: drop the cache" in review_rulings("fix-1", False, ROUNDS, [])
