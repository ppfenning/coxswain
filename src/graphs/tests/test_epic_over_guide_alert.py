"""A call that finished past its guide is told to the operator once, with its cost and its guide.

The end-to-end proof, a real `cox route launch epic` whose build finishes past its guide, is smoke/test_over_guide.py.
"""

from __future__ import annotations

from harness.epic_run import over_guide_notes

OVER = {"id": "c1", "role": "build", "task_id": "t1-probe", "cost_usd": 1.5, "ceiling_usd": 0.6, "over_guide": True}
WITHIN = {"id": "c2", "role": "plan", "task_id": "t2-next", "cost_usd": 0.2, "ceiling_usd": 0.6}


def test_an_over_guide_row_gives_one_note_carrying_the_cost_and_the_guide() -> None:
    [(call_id, ref, note)] = over_guide_notes([OVER, WITHIN, OVER], told=())
    assert (call_id, ref) == ("c1", "coxswain://task/t1-probe")
    assert "node 'build' cost $1.50 of guide $0.60" in note


def test_a_call_already_told_gives_no_second_note() -> None:
    assert over_guide_notes([OVER], told={"c1"}) == []
