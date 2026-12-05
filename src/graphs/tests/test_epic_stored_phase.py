"""A phase is finished by its stored task state, not by what this run happened to build."""

from __future__ import annotations

import pytest

from harness.cause_rule import classify_cause
from harness.epic import open_in_phase, phase_status, quarantine_task
from harness.epic_batch import MERGE_STAGE_REASON, surviving_branch_reason
from tests.test_epic_store_authority_write import _ctx, _put, _row_state, item  # noqa: F401 -- item is a fixture

MERGED = {"id": "m", "phase": "p1", "state": "approved", "merged": True}
UNMERGED = {"id": "u", "phase": "p1", "state": "approved", "merged": False}
QUARANTINED = {"id": "q", "phase": "p1", "state": "quarantined"}


@pytest.mark.parametrize(
    ("land_at", "expected"),
    [("ticket", []), ("level", []), ("task", ["u"])],
)
def test_an_approved_item_from_an_earlier_run_is_open_only_when_unmerged_at_task(
    land_at: str, expected: list[str]
) -> None:
    assert open_in_phase([MERGED, UNMERGED], "p1", (), land_at) == expected


def test_done_and_dropped_items_are_finished_and_other_states_are_open() -> None:
    items = [
        {"id": "a", "phase": "p1", "state": "done"},
        {"id": "b", "phase": "p1", "state": "dropped"},
        {"id": "c", "phase": "p1", "state": "ready"},
        QUARANTINED,
        {"id": "z", "phase": "p2", "state": "ready"},
    ]
    assert open_in_phase(items, "p1", (), "task") == ["c", "q"]


def _status(items: list[dict], land_at: str = "ticket") -> tuple[str, str]:
    return phase_status(
        {"goal_met": True},
        validated=True,
        ready=[],
        quarantined=[],
        items=items,
        phase="p1",
        landed=True,
        branch="phase/p1",
        land_at=land_at,
    )


def test_a_stored_quarantined_item_keeps_the_phase_partial_despite_a_met_goal() -> None:
    assert _status([MERGED, QUARANTINED]) == ("partial", "a task in the phase is quarantined")


def test_stored_approved_items_complete_the_phase_by_the_same_rule() -> None:
    assert _status([UNMERGED, {"id": "d", "phase": "p1", "state": "dropped"}])[0] == "complete"


@pytest.mark.parametrize(
    "why",
    [
        "the merge into the phase branch was not attempted",
        "the merge into the phase branch was refused or conflicted",
        "the merge added nothing to the phase branch",
    ],
)
def test_a_merge_stage_refusal_is_the_harness_s_cause(why: str) -> None:
    assert classify_cause("infra", surviving_branch_reason(why)) == "harness"
    assert classify_cause("infra", f"work not on a surviving branch: {why}") == "harness"


def test_a_check_failure_keeps_cause_code_and_an_unrelated_draft_reason_is_not_tagged() -> None:
    assert classify_cause("refused", "configured check failed: lint") == "code"
    assert surviving_branch_reason("the draft did not land") == "work not on a surviving branch: the draft did not land"


def _attempt_causes(ctx) -> list[str]:
    conn = ctx.store.conn
    rows = conn.query_all(f"SELECT cause FROM attempts WHERE task_id = {conn.dialect.placeholder} ORDER BY seq", ("t1",))
    return [r[0] for r in rows]


def test_a_merge_added_nothing_refusal_records_no_attempt_and_leaves_the_task_ready(store_conn, item) -> None:  # noqa: F811
    ctx = _ctx(store_conn, "store")
    _put(ctx, item, "ready")
    reason = surviving_branch_reason("the merge added nothing to the phase branch")
    assert reason.startswith(MERGE_STAGE_REASON)
    entry = quarantine_task(
        ctx, {}, phase="p1", task="t1", reason=reason, kind="infra", cause=("harness", "work not on a surviving branch")
    )
    assert entry["kind"] == "no_work"
    assert f"not recorded: {reason}" in entry["reason"]
    assert _attempt_causes(ctx) == []
    assert _row_state(ctx) == "ready"


def test_a_configured_check_failure_still_records_an_attempt_with_cause_code(store_conn, item) -> None:  # noqa: F811
    ctx = _ctx(store_conn, "store")
    _put(ctx, item, "ready")
    entry = quarantine_task(ctx, {}, phase="p1", task="t1", reason="configured check failed: lint", kind="refused")
    assert entry["kind"] == "refused"
    assert _attempt_causes(ctx) == ["code"]
    assert _row_state(ctx) == "quarantined"


def test_any_other_harness_fault_still_records_an_attempt(store_conn, item) -> None:  # noqa: F811
    ctx = _ctx(store_conn, "store")
    _put(ctx, item, "ready")
    quarantine_task(ctx, {}, phase="p1", task="t1", reason="harness fault: check 'lint' could not run: x", kind="infra")
    assert _attempt_causes(ctx) == ["harness"]
