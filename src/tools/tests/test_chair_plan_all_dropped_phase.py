"""A phase whose tasks were all dropped settles approved from the chair's queue pass, so the initiative review whose
wait it was queues its next round. The pure filter agrees with the store's `settle` about which rows move."""

import pytest

from agent_tools import chair_phase_queue, phase_all_dropped
from agent_tools.chair_facts_read import settled_phases

NOW = "2026-12-05T10:00:00Z"
LAPSED, LIVE = "2026-12-05T09:00:00Z", "2026-12-05T11:00:00Z"


def _row(task: str, phase: str, state: str) -> dict:
    return {"id": task, "initiative": "i", "phase": phase, "state": state, "needs": []}


def _task(task: str, phase: str, state: str) -> dict:
    return {"initiative": "ship", "task_id": task, "phase": phase, "state": state, "merged_commit": ""}


def _stored(phase: str, state: str, outcome: str = "", lease_until: str = "") -> dict:
    return {"initiative": "ship", "phase": phase, "state": state, "outcome": outcome, "requires_json": [],
            "band": 1, "seq": 0, "repo": "", "claim_epoch": 1, "attempts": 1, "lease_until": lease_until}


def _plan(stored: list[dict], tasks: list[dict]) -> list[dict]:
    queue = {"rows": stored, "readable": True, "lane_prereqs": False, "phase_initiatives": ["ship"], "closed": [],
             "tasks": tasks}
    actions = chair_phase_queue.plan({"phase_queue": queue, "limits": {"hard_stop": False}}, NOW)
    return [c for a in actions for c in a.get("changes", [])]


def test_settled_phases_names_each_all_dropped_phase():
    rows = [_row("a", "p1", "dropped"), _row("b", "p1", "dropped"), _row("c", "p2", "dropped"), _row("d", "p2", "ready")]
    assert settled_phases(rows) == ["p1"]
    assert settled_phases([]) == []  # a phase with no rows is unknown, not dropped


@pytest.mark.parametrize("row", [
    _stored("revise-1", "waiting"), _stored("revise-1", "ready"), _stored("revise-1", "cancelled"),
    _stored("revise-1", "finished", "failed"), _stored("revise-1", "finished", "revised"),
    _stored("revise-1", "claimed", lease_until=LAPSED)])
def test_a_row_of_an_all_dropped_phase_the_store_can_settle_is_settled(row):
    tasks = [_task("t1", "revise-1", "dropped")]
    assert chair_phase_queue.settles([row], tasks, NOW) == [
        {"op": "settle", "initiative": "ship", "phase": "revise-1", "reason": phase_all_dropped.REASON}]


@pytest.mark.parametrize("row", [
    _stored("revise-1", "claimed", lease_until=LIVE), _stored("revise-1", "built"),
    _stored("revise-1", "finished", "quarantined"), _stored("revise-1", "finished", "approved")])
def test_a_row_the_store_refuses_to_settle_is_left_alone(row):
    assert chair_phase_queue.settles([row], [_task("t1", "revise-1", "dropped")], NOW) == []


def test_a_row_of_a_phase_with_a_task_left_is_not_settled():
    tasks = [_task("t1", "p1", "dropped"), _task("t2", "p1", "ready")]
    assert chair_phase_queue.settles([_stored("p1", "finished", "failed")], tasks, NOW) == []


def test_the_queue_pass_settles_a_failed_revision_row_beside_the_review_waiting_on_it():
    tasks = [_task("t1", "revise-1", "dropped")]
    stored = [_stored("revise-1", "finished", "failed"), _stored("initiative", "finished", "revised")]
    found = _plan(stored, tasks)
    assert [(c["op"], c["phase"], c["reason"]) for c in found] == [("settle", "revise-1", phase_all_dropped.REASON)]


def test_the_queue_pass_emits_no_settle_for_a_live_claim_or_a_quarantined_row():
    tasks = [_task("t1", "revise-1", "dropped"), _task("t2", "revise-2", "dropped")]
    stored = [_stored("revise-1", "claimed", lease_until=LIVE), _stored("revise-2", "finished", "quarantined")]
    assert [c for c in _plan(stored, tasks) if c["op"] == "settle"] == []
