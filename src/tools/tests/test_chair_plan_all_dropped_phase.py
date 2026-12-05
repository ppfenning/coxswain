"""An all-dropped phase is settled approved: the chair reads it so, plans no relaunch of it, and the initiative review
whose wait it was queues its next round."""

from agent_tools import phase_all_dropped
from agent_tools.chair_facts_read import phase_facts, settled_phases
from agent_tools.chair_plan_recover import plan_recover
from harness import initiative_review as ir
from tests.test_chair_initiative_review import DONE, PHASES, _changes, _record, _review, _rounds, _tasks
from tests.test_chair_plan_recover import _facts

REVISION = {"title": "Revise", "body": "b"}


def _row(task: str, phase: str, state: str) -> dict:
    return {"id": task, "initiative": "i", "phase": phase, "state": state, "needs": []}


def _kinds(initiative: dict) -> list[str]:
    return [a["kind"] for a in plan_recover(_facts([initiative], []))]


def test_settled_phases_names_each_all_dropped_phase_with_the_reason():
    rows = [_row("a", "p1", "dropped"), _row("b", "p1", "dropped"), _row("c", "p2", "dropped"), _row("d", "p2", "ready")]
    assert settled_phases(rows) == {"p1": phase_all_dropped.REASON}
    assert settled_phases([]) == {}  # a phase with no rows is unknown, not dropped


def test_a_phase_of_dropped_tasks_is_never_listed_ready_and_a_phase_with_a_ready_task_still_is():
    rows = [_row("a", "p1", "dropped"), _row("b", "p2", "ready")]
    assert [p["phase"] for p in phase_facts(rows, "task")] == ["p2"]


def test_an_initiative_whose_only_open_work_is_a_settled_phase_plans_no_relaunch():
    stale = {"id": "t1", "phase": "revise-1", "needs": []}
    base = {"id": "i", "started": True, "ready_tasks": [stale], "landed": set()}
    assert _kinds(base) == ["clear_branches", "relaunch"]
    settled = {**base, "settled_phases": {"revise-1": phase_all_dropped.REASON}}
    assert _kinds(settled) == []


def test_a_settled_phase_beside_a_ready_task_of_another_phase_still_relaunches():
    ready = [{"id": "t1", "phase": "revise-1", "needs": []}, {"id": "t2", "phase": "p3", "needs": []}]
    initiative = {"id": "i", "started": True, "ready_tasks": ready, "landed": set(),
                  "settled_phases": {"revise-1": phase_all_dropped.REASON}}
    assert _kinds(initiative) == ["clear_branches", "relaunch"]


def test_the_review_waiting_on_a_dropped_revision_phase_queues_its_next_round():
    dropped = [*DONE, *_tasks(("revise-1", "revise-1", "dropped"))]
    stored = [*PHASES, _review("finished", "revised")]
    (again,) = _changes([_record("p1", "p2")], dropped, stored, _rounds("revise", revision=REVISION))
    assert (again["op"], again["phase"]) == (ir.REREVIEW_OP, ir.QUEUE_PHASE)
