"""A phase is finished by its stored task state, not by what this run happened to build.

Task notes. Common cause of the four 'tasks not rolled up' failures (p1-b, unstick, stick, p1-named): a merge into the
phase branch that added nothing or was refused, which `quarantine_task` dropped with no attempt row, so the phase verdict
could not see the harness fault. unknown: the run-log lines of the four runs, which this build could not read; the check
that proves the cause is test_epic_store_authority_write.py::test_a_merge_added_nothing_refusal_records_a_non_counting_fault_row_and_leaves_the_task_ready.
"""

from __future__ import annotations

import pytest

from harness.epic import open_in_phase, phase_status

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
