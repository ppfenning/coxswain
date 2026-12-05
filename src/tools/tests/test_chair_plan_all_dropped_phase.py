"""A phase whose tasks were all dropped settles approved from the chair's queue pass. The chair offers the store every
such row bar an approved one, and the store's own UPDATE decides which move (`test_store_phases`)."""

import pytest

from agent_tools import chair_phase_queue, phase_all_dropped

NOW = "2026-12-05T10:00:00Z"
LAPSED, LIVE = "2026-12-05T09:00:00Z", "2026-12-05T11:00:00Z"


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


@pytest.mark.parametrize("row", [
    _stored("revise-1", "waiting"), _stored("revise-1", "ready"), _stored("revise-1", "cancelled"),
    _stored("revise-1", "finished", "failed"), _stored("revise-1", "finished", "revised"),
    _stored("revise-1", "claimed", lease_until=LAPSED), _stored("revise-1", "claimed", lease_until=LIVE)])
def test_a_row_of_an_all_dropped_phase_is_offered_to_the_store_to_settle(row):
    tasks = [_task("t1", "revise-1", "dropped")]
    one = [{"op": "settle", "initiative": "ship", "phase": "revise-1", "reason": phase_all_dropped.REASON}]
    assert chair_phase_queue.settles([row], tasks) == one
    assert [c for c in _plan([row], tasks) if c["op"] == "settle"] == one


def test_an_approved_row_of_an_all_dropped_phase_is_not_offered_again():
    tasks = [_task("t1", "revise-1", "dropped")]
    assert chair_phase_queue.settles([_stored("revise-1", "finished", "approved")], tasks) == []
    assert [c for c in _plan([_stored("revise-1", "finished", "approved")], tasks) if c["op"] == "settle"] == []


def test_a_row_of_a_phase_with_a_task_left_is_not_settled():
    tasks = [_task("t1", "p1", "dropped"), _task("t2", "p1", "ready")]
    assert chair_phase_queue.settles([_stored("p1", "finished", "failed")], tasks) == []


def test_a_phase_with_no_task_row_is_unknown_not_dropped():
    tasks = [_task("t1", "p1", "dropped")]
    assert chair_phase_queue.settles([_stored("p2", "ready")], tasks) == []
    assert chair_phase_queue.settles([_stored("p1", "ready")], []) == []
