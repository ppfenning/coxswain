from agent_tools.chair_facts import initiative_facts
from agent_tools.chair_facts_read import phase_row_facts


def _queue(phase: str, state: str, outcome: str = "", updated_at: str = "", initiative: str = "x", kind: str = "phase") -> dict:
    return {"initiative": initiative, "phase": phase, "kind": kind, "state": state, "outcome": outcome, "updated_at": updated_at}


def test_open_rows_carry_their_state_finish_time_and_outcome_and_the_rest_add_no_entry():
    rows = [
        _queue("p1", "finished", "failed", "2026-12-15T09:30:00Z"),
        _queue("p2", "finished", "quarantined", "2026-12-15T10:00:00Z"),
        _queue("p3", "waiting"),
        _queue("p4", "ready"),
        _queue("p5", "claimed"),
        _queue("p6", "built"),
        _queue("p7", "finished", "approved", "2026-12-15T09:00:00Z"),
        _queue("p8", "cancelled"),
        _queue("initiative", "finished", "failed", "2026-12-15T09:00:00Z", kind="initiative_review"),
        _queue("p9", "ready", initiative="y"),
    ]
    assert phase_row_facts(rows, "x") == [
        {"phase": "p1", "state": "failed", "finished_at": "2026-12-15T09:30:00Z", "outcome": "failed"},
        {"phase": "p2", "state": "quarantined", "finished_at": "2026-12-15T10:00:00Z", "outcome": ""},
        {"phase": "p3", "state": "waiting", "finished_at": "", "outcome": ""},
        {"phase": "p4", "state": "ready", "finished_at": "", "outcome": ""},
        {"phase": "p5", "state": "claimed", "finished_at": "", "outcome": ""},
        {"phase": "p6", "state": "claimed", "finished_at": "", "outcome": ""},
    ]


def _docket() -> dict:
    return {"initiatives": [{"id": "x", "started": False, "ready_tasks": [], "landed": []}]}


def test_initiative_facts_carries_phase_rows_only_when_the_queue_rows_were_read_and_name_it():
    queue = [_queue("p1", "finished", "failed", "2026-12-15T09:30:00Z"), _queue("p2", "ready")]
    (with_rows,) = initiative_facts(_docket(), set(), queue_rows=queue)
    assert [(r["phase"], r["state"]) for r in with_rows["phase_rows"]] == [("p1", "failed"), ("p2", "ready")]
    (unread,) = initiative_facts(_docket(), set())
    (no_rows,) = initiative_facts(_docket(), set(), queue_rows=[_queue("p1", "ready", initiative="y")])
    assert "phase_rows" not in unread
    assert "phase_rows" not in no_rows
