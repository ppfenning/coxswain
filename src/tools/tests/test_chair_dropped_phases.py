"""A phase whose every task is dropped is not wanted by the chair, and its stored ready row is withdrawn."""

from agent_tools import chair_phase_queue as cpq

NOW = "2026-12-02T00:00:00Z"


def _task(phase, state, task_id="t"):
    return {"initiative": "ship", "phase": phase, "task_id": task_id, "state": state}


def test_only_a_phase_with_every_task_dropped_is_listed():
    tasks = [_task("p1", "dropped", "a"), _task("p1", "dropped", "b"), _task("p2", "dropped", "c"), _task("p2", "ready", "d")]
    assert cpq.dropped_phases(tasks) == frozenset({("ship", "p1")})
    assert cpq.dropped_phases([]) == frozenset()


def test_a_ready_row_of_a_dropped_phase_is_withdrawn_with_the_phase_withheld():
    dropped = cpq.dropped_phases([_task("p1", "dropped")])
    stored = [{"initiative": "ship", "phase": "p1", "state": "ready", "kind": "build", "repo": "", "requires_json": [],
               "band": 1, "seq": 0, "attempts": 0, "claim_epoch": 0, "lease_until": ""}]
    found = cpq.changes([], stored, NOW, held_phases=dropped)
    assert [(c["op"], c["initiative"], c["phase"]) for c in found] == [("withdraw", "ship", "p1")]
