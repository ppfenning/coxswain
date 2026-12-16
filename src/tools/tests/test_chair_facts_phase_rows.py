from agent_tools.chair_facts import initiative_facts
from agent_tools.chair_facts_read import phase_row_facts


def _queue(phase: str, state: str, outcome: str = "", updated_at: str = "", initiative: str = "x", kind: str = "phase") -> dict:
    return {"initiative": initiative, "phase": phase, "kind": kind, "state": state, "outcome": outcome, "updated_at": updated_at}


def test_a_finished_failed_row_is_failed_with_its_finish_time_and_outcome():
    rows = [_queue("p1", "finished", "failed", "2026-12-15T09:30:00Z")]
    assert phase_row_facts(rows, "x") == [
        {"phase": "p1", "state": "failed", "finished_at": "2026-12-15T09:30:00Z", "outcome": "failed"}
    ]


def test_a_finished_quarantined_row_is_quarantined_with_its_finish_time_and_no_outcome():
    rows = [_queue("p1", "finished", "quarantined", "2026-12-15T10:00:00Z")]
    assert phase_row_facts(rows, "x") == [
        {"phase": "p1", "state": "quarantined", "finished_at": "2026-12-15T10:00:00Z", "outcome": ""}
    ]


def test_waiting_ready_and_claimed_rows_carry_no_finish_time_or_outcome():
    rows = [_queue("p1", "waiting"), _queue("p2", "ready"), _queue("p3", "claimed"), _queue("p4", "built")]
    assert [(r["phase"], r["state"], r["finished_at"], r["outcome"]) for r in phase_row_facts(rows, "x")] == [
        ("p1", "waiting", "", ""),
        ("p2", "ready", "", ""),
        ("p3", "claimed", "", ""),
        ("p4", "claimed", "", ""),
    ]


def test_approved_and_cancelled_rows_the_review_row_and_other_initiatives_add_no_entry():
    rows = [
        _queue("p1", "finished", "approved", "2026-12-15T09:00:00Z"),
        _queue("p2", "cancelled"),
        _queue("initiative", "finished", "failed", "2026-12-15T09:00:00Z", kind="initiative_review"),
        _queue("p3", "ready", initiative="y"),
    ]
    assert phase_row_facts(rows, "x") == []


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
