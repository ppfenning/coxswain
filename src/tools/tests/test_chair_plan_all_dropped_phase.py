"""A phase whose tasks were all dropped settles approved from the chair's queue pass, so the initiative review whose
wait it was queues its next round. The pure filter agrees with the store's `settle` about which rows move."""

import pytest

from agent_tools import chair_phase_queue, phase_all_dropped, worker_ports
from harness import initiative_review, store_phases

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


def test_a_phase_with_no_task_row_is_unknown_not_dropped():
    tasks = [_task("t1", "p1", "dropped")]
    assert chair_phase_queue.settles([_stored("p2", "ready")], tasks, NOW) == []
    assert chair_phase_queue.settles([_stored("p1", "ready")], [], NOW) == []


def test_the_queue_pass_emits_no_settle_for_a_live_claim_or_a_quarantined_row():
    tasks = [_task("t1", "revise-1", "dropped"), _task("t2", "revise-2", "dropped")]
    stored = [_stored("revise-1", "claimed", lease_until=LIVE), _stored("revise-2", "finished", "quarantined")]
    assert [c for c in _plan(stored, tasks) if c["op"] == "settle"] == []


STORE_STATES = [("waiting", "", ""), ("ready", "", ""), ("cancelled", "", ""), ("finished", "failed", ""),
                ("finished", "revised", ""), ("finished", "approved", ""), ("finished", "quarantined", ""),
                ("built", "", ""), ("claimed", "", "2000-01-01T00:00:00Z"), ("claimed", "", "2999-01-01T00:00:00Z")]


@pytest.mark.parametrize(("state", "outcome", "lease"), STORE_STATES)
def test_the_chair_filter_agrees_with_the_store_about_which_rows_a_settle_moves(tmp_path, state, outcome, lease):
    insert = {"op": "insert", "initiative": "ship", "phase": "revise-1", "kind": "build", "repo": "", "requires": [],
              "band": 1, "seq": 0}
    settle = {"op": "settle", "initiative": "ship", "phase": "revise-1", "reason": phase_all_dropped.REASON}
    store = worker_ports.Store(tmp_path)
    try:
        store.call(lambda c: store_phases.apply_changes(c, [insert], "chair-loop"))
        marks = "state = {0}, outcome = {0}, lease_until = {0}"
        store.call(lambda c: c.execute(
            f"UPDATE phase_queue SET {marks.format(c.dialect.placeholder)} "
            f"WHERE initiative = {c.dialect.placeholder} AND phase = {c.dialect.placeholder}",
            (state, outcome, lease, "ship", "revise-1")))
        before = store.call(lambda c: store_phases.get_row(c, "ship", "revise-1"))
        moved = store.call(lambda c: store_phases.apply_changes(c, [settle], "chair-loop"))
        after = store.call(lambda c: store_phases.get_row(c, "ship", "revise-1"))
    finally:
        store.close()
    assert before is not None and after is not None
    assert (moved == 1) == chair_phase_queue._settleable(before, NOW)
    if moved:
        assert (after["state"], after["outcome"], after["reason"]) == ("finished", "approved", phase_all_dropped.REASON)


def _review_row(outcome: str) -> dict:
    return {**_stored(initiative_review.QUEUE_PHASE, "finished", outcome), "kind": initiative_review.KIND, "seq": 2}


def test_once_the_all_dropped_revision_phase_settles_approved_the_review_queues_its_next_round():
    record = {"initiative": "ship", "repo": "app", "branch": "init/ship", "parent": "main", "state": "building",
              "lane_model": "phase", "phases": {"p1": {"state": "merged", "tip": "p1-tip"}}}
    rounds = {"ship": [{"round": 1, "verdict": "revise", "reason": "r1", "head_sha": "h1", "revision_json": {},
                        "cost_usd": 0.0}]}
    tasks = [_task("t0", "p1", "approved"), _task("revise-1", "revise-1", "dropped")]
    queue = {"readable": True, "lane_prereqs": False, "phase_initiatives": ["ship"], "closed": [], "tasks": tasks,
             "records": [record], "initiative_rounds": rounds}

    def ops(rows: list[dict]) -> list[tuple[str, str]]:
        facts = {"phase_queue": {**queue, "rows": rows}, "limits": {"hard_stop": False}}
        return [(c["op"], c["phase"]) for a in chair_phase_queue.plan(facts, NOW) for c in a.get("changes", [])]

    failed = [_stored("p1", "finished", "approved"), _stored("revise-1", "finished", "failed"), _review_row("revised")]
    settled = [failed[0], _stored("revise-1", "finished", "approved"), failed[2]]
    assert ops(failed) == [("settle", "revise-1"), (initiative_review.REREVIEW_OP, initiative_review.QUEUE_PHASE)]
    assert ops(settled) == [(initiative_review.REREVIEW_OP, initiative_review.QUEUE_PHASE)]
