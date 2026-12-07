"""A conflicted record whose branch now merges its parent leaves `conflicted` on the next pass, and its land opens the PR.

Real `cox lander once` and `cox lander status` against a real clone of a real bare origin and the store, seeded as the
send-back leaves it (`smoke.test_lander_conflict_requeue.conflicted_land`). While the branch has not moved, the pass
does nothing and the status names the conflicting path; once the operator merges main in and pushes, one pass clears the
record, drops the integrate task, requeues the failed land and opens the pull request; the pass after only waits on it.
The same holds when the resolution is pushed from a second clone, not the lander's (2026-12-06): the lander's own
init/ship is then stale, and the pass judges the tip origin holds.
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
from smoke.test_lander_lanes import _git, _item, _record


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


def test_a_resolution_pushed_from_another_clone_is_seen_by_one_pass_which_clears_requeues_and_opens_the_pr(sandbox, tmp_path):
    repo, tip = conflicted_land(sandbox, tmp_path)
    # Another machine's clone resolves the conflict and pushes; the lander's clone is not touched and keeps the old tip.
    other = tmp_path / "other"
    _git(sandbox, tmp_path, "clone", "--quiet", str(tmp_path / "app.git"), str(other))
    _git(sandbox, other, "checkout", "--quiet", "init/ship")
    _git(sandbox, other, "merge", "--quiet", "--no-edit", "-s", "ours", "origin/main")
    _git(sandbox, other, "push", "--quiet", "origin", "init/ship")
    pushed = _git(sandbox, other, "rev-parse", "init/ship")
    assert _git(sandbox, repo, "rev-parse", "refs/heads/init/ship") == tip != pushed, "the lander's branch is stale"

    moved = lander(sandbox, "once")

    assert moved[:4] == [
        "ship: main now merges cleanly into init/ship; the conflict is cleared",
        "ship: dropped integrate task ship-t2",
        "sweep: requeued ship to land: main no longer conflicts with init/ship",
        "opened the pull request for ship: local forge: no pull request",
    ], moved
    row = _item(sandbox, LAND)
    assert (row["state"], row["attempts"], row["reason"]) == ("queued", 0, "sweep"), row
    assert (_record(sandbox, "ship")["state"], _task_state(sandbox)) == ("pr_open", "dropped")
    assert _git(sandbox, repo, "rev-parse", "refs/heads/init/ship") == pushed, "the lander's branch was brought forward"
    status = lander(sandbox, "status")
    assert status[:2] == ["ship: pr_open on init/ship -> main  local forge: no pull request",
                          "  phases: integrate merged, p1 merged"], status
    assert RETRY not in status, status
