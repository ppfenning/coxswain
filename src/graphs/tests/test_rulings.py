"""The rulings block a revision phase's review reads: literal inputs, no doubles."""

from __future__ import annotations

from graphs.delivery.prior_rulings import OVERRULE_RULE, Ruling, ruling_lines
from harness import initiative_review, phase_lane
from harness.rulings import is_revision_phase, operator_rulings, review_rulings, ruling_block

ROUNDS = [
    {"round": 1, "revision": {"ordered": ["a.py: drop the cache", "b.py: remove the retry shim"]}},
    {"round": 2, "revision": {"title": "no ordered key"}},
    {"round": 3, "revision": "not a mapping"},
]
NOTES = "Built the cache.\nOperator ruling: keep the shim removed.\nOperator said nothing.\n  Operator ruling two: no retries."


def test_a_revision_phase_is_one_whose_id_starts_revise_or_fix() -> None:
    assert [is_revision_phase(p) for p in ("revise-1", "fix-2", "p1-core", "", "revised")] == [True, True, False, False, False]


def test_the_phase_ids_the_initiative_review_names_are_revision_phases() -> None:
    assert is_revision_phase(initiative_review.revision_phase(1)) and is_revision_phase(initiative_review.fix_phase(1))


def test_a_label_prefixes_each_ruling_line_and_none_leaves_them_as_they_were() -> None:
    held = [Ruling(2, ("a", "b")), Ruling(3, ())]
    assert ruling_lines(held) == ["round 2 ordered: a; b"]
    assert ruling_lines(held, label="initiative ") == ["initiative round 2 ordered: a; b"]


def test_only_note_lines_that_begin_operator_and_contain_ruling_are_rulings() -> None:
    assert operator_rulings(NOTES) == ["Operator ruling: keep the shim removed.", "Operator ruling two: no retries."]


def test_no_edit_and_no_ruling_is_an_empty_block() -> None:
    assert ruling_block([], []) == ""


def test_the_block_has_each_line_then_the_rule() -> None:
    lines = ruling_block([Ruling(1, ("x", "y"))], ["Operator ruling: z"]).splitlines()
    assert lines[1:3] == ["initiative round 1 ordered: x; y", "Operator ruling: z"]
    assert lines[-1] == OVERRULE_RULE


def test_an_ordinary_phase_gets_no_block_whatever_it_is_given() -> None:
    assert review_rulings("p1-core", False, ROUNDS, [{"body": NOTES}]) == ""


def test_a_revision_phase_gets_the_rounds_edits_and_the_task_rulings_once_each() -> None:
    block = review_rulings("revise-2", False, ROUNDS, [{"body": NOTES}, {"body": "Operator ruling: keep the shim removed."}])
    assert block.count("Operator ruling: keep the shim removed.") == 1
    assert "initiative round 1 ordered: a.py: drop the cache; b.py: remove the retry shim" in block
    assert "Operator ruling two: no retries." in block
    assert block.count(OVERRULE_RULE) == 1


def test_the_initiative_review_gets_the_operator_rulings_and_no_round_lines() -> None:
    block = review_rulings("", True, ROUNDS, [{"body": NOTES}])
    assert "Operator ruling: keep the shim removed." in block and "ordered:" not in block
    assert review_rulings("", True, ROUNDS, [{"body": "no note"}]) == ""


def test_only_a_revision_phase_gets_the_initiative_s_tasks_for_its_rulings():
    items = [
        {"id": "t1", "phase": "p1", "state": "approved", "body": "x"},
        {"id": "t2", "phase": "p2", "state": "ready", "body": "y"},
        {"id": "t3", "phase": "p2", "state": "dropped", "body": "z"},
        {"id": "r1", "phase": "revise-3", "state": "ready", "body": "w"},
    ]
    assert sorted(phase_lane.initiative_items_for("revise-3", items)) == ["r1", "t1", "t2"]
    assert sorted(phase_lane.initiative_items_for("fix-2", items)) == ["r1", "t1", "t2"]
    assert phase_lane.initiative_items_for("p2", items) == {}
    assert phase_lane.initiative_items_for("integrate", items) == {}
