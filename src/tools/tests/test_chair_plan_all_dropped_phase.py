"""A phase whose tasks were all dropped settles approved from the chair's queue pass, so the initiative review whose
wait it was queues its next round."""

from agent_tools import chair_phase_queue, phase_all_dropped
from agent_tools.chair_facts_read import phase_facts, settled_phases
from harness import initiative_review as ir
from tests.test_chair_initiative_review import DONE, PHASES, _changes, _record, _review, _rounds, _tasks

REVISION = {"title": "Revise", "body": "b"}
NOW = "2026-12-05T10:00:00Z"


def _row(task: str, phase: str, state: str) -> dict:
    return {"id": task, "initiative": "i", "phase": phase, "state": state, "needs": []}


def _task(task: str, phase: str, state: str) -> dict:
    return {"initiative": "ship", "task_id": task, "phase": phase, "state": state, "merged_commit": ""}


def _stored(phase: str, state: str, outcome: str = "") -> dict:
    return {"initiative": "ship", "phase": phase, "state": state, "outcome": outcome, "requires_json": [],
            "band": 1, "seq": 0, "repo": "", "claim_epoch": 1, "attempts": 1, "lease_until": ""}


def _plan(stored: list[dict], tasks: list[dict]) -> list[dict]:
    queue = {"rows": stored, "readable": True, "lane_prereqs": False, "phase_initiatives": ["ship"], "closed": [],
             "tasks": tasks}
    actions = chair_phase_queue.plan({"phase_queue": queue, "limits": {"hard_stop": False}}, NOW)
    return [c for a in actions for c in a.get("changes", [])]


def test_settled_phases_names_each_all_dropped_phase():
    rows = [_row("a", "p1", "dropped"), _row("b", "p1", "dropped"), _row("c", "p2", "dropped"), _row("d", "p2", "ready")]
    assert settled_phases(rows) == ["p1"]
    assert settled_phases([]) == []  # a phase with no rows is unknown, not dropped


def test_a_phase_with_a_ready_task_is_still_listed_ready():
    rows = [_row("a", "p1", "dropped"), _row("b", "p2", "ready")]
    assert [p["phase"] for p in phase_facts(rows, "task")] == ["p2"]


def test_a_row_of_an_all_dropped_phase_is_settled_approved_in_any_state_but_approved():
    tasks = [_task("t1", "revise-1", "dropped"), _task("t2", "p1", "approved")]
    stored = [_stored("revise-1", "finished", "failed"), _stored("p1", "ready")]
    assert chair_phase_queue.settles(stored, tasks) == [
        {"op": "settle", "initiative": "ship", "phase": "revise-1", "reason": phase_all_dropped.REASON}]
    assert chair_phase_queue.settles([_stored("revise-1", "finished", "approved")], tasks) == []


def test_the_queue_pass_settles_a_failed_revision_row_beside_the_review_waiting_on_it():
    tasks = [_task("t1", "revise-1", "dropped")]
    stored = [_stored("revise-1", "finished", "failed"), _stored("initiative", "finished", "revised")]
    found = _plan(stored, tasks)
    assert [(c["op"], c["phase"], c["reason"]) for c in found] == [("settle", "revise-1", phase_all_dropped.REASON)]


def test_the_review_queues_its_next_round_once_the_dropped_revision_row_reads_approved():
    done = [*DONE, *_tasks(("revise-1", "revise-1", "dropped"))]
    approved = _stored("revise-1", "finished", "approved") | {"seq": 2}
    stored = [*PHASES, approved, _review("finished", "revised")]
    (again,) = _changes([_record("p1", "p2")], done, stored, _rounds("revise", revision=REVISION))
    assert (again["op"], again["phase"]) == (ir.REREVIEW_OP, ir.QUEUE_PHASE)
