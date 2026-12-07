"""A conflicted record whose branch now merges its parent leaves `conflicted` on the next pass, and its land opens the PR.

Real `cox lander once` and `cox lander status` against a real clone of a real bare origin and the store, seeded as the
send-back leaves it (`smoke.test_lander_conflict_requeue.conflicted_land`). While the branch still conflicts, the pass
does nothing and the status names the conflicting path; once the operator merges main in and pushes, one pass clears the
record, drops the integrate task, requeues the failed land and opens the pull request; the pass after only waits on it.
"""
from __future__ import annotations

from smoke.test_lander_conflict_requeue import (
    CONFLICT,
    LAND,
    RETRY,
    _task_state,
    conflicted_land,
    lander,
    push_to_branch,
)
from smoke.test_lander_lanes import _item, _record


def test_a_conflicted_record_reads_assembled_once_its_branch_merges_the_parent_and_its_land_opens_the_pr(sandbox, tmp_path):
    repo, _tip = conflicted_land(sandbox, tmp_path)

    assert lander(sandbox, "once") == ["lander: nothing to do"]
    status = lander(sandbox, "status")
    assert status[:2] == ["ship: conflicted on init/ship -> main", "  phases: integrate open, p1 merged"], status
    assert f"{LAND}: failed, waiting 0m, 1 attempt(s): {CONFLICT}" in status and RETRY in status, status

    push_to_branch(sandbox, repo, merge_main=True)
    moved = lander(sandbox, "once")

    assert "ship: main now merges cleanly into init/ship; the conflict is cleared" in moved, moved
    assert moved[-1] == f"{LAND}: waiting: the pull request is open and its merge waits for a person: local forge: no pull request", moved
    record = _record(sandbox, "ship")
    assert (record["state"], record["error"]) == ("pr_open", ""), record
    assert _task_state(sandbox) == "dropped"
    assert lander(sandbox, "status")[:2] == ["ship: pr_open on init/ship -> main  local forge: no pull request",
                                             "  phases: integrate merged, p1 merged"]

    again = lander(sandbox, "once")

    assert again == [f"{LAND}: waiting: the pull request is open and its merge waits for a person: local forge: no pull request"], again
    assert (_record(sandbox, "ship")["state"], _item(sandbox, LAND)["attempts"]) == ("pr_open", 0)
