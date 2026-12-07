"""A conflicted record whose parent now merges cleanly is re-derived `assembled`, with its integrate entry merged."""
import pytest

from agent_tools.lander import open_integrate_tasks, rederived_state
from core import landing_record as lr

T0 = "2026-12-06T10:00:00Z"
T1 = "2026-12-06T10:05:00Z"


def _record(**fields):
    base = lr.new_record("ship", repo="repo", branch="init/ship", parent="main", base_sha="b" * 40, now=T0)
    return {**base, "state": "conflicted", "phases": {"p1": {"state": "merged"}, "integrate": {"state": "conflicted"}}, **fields}


def _task(ident, phase, state):
    return {"id": ident, "phase": phase, "state": state, "needs": []}


def test_the_integrate_task_is_dropped_so_the_record_resolves_and_its_entry_reads_merged():
    tasks = [_task("a", "p1", "done"), _task("i", "integrate", "ready")]
    assert open_integrate_tasks(tasks) == ["i"]
    settled = [_task("a", "p1", "done"), _task("i", "integrate", "dropped")]
    assert lr.resolved_conflict(_record(), "up_to_date", settled) is True
    after = lr.assembled_after_conflict(_record(), T1)
    assert (after["state"], after["phases"]["integrate"]["state"], after["updated_at"]) == ("assembled", "merged", T1)


def test_a_branch_that_still_conflicts_leaves_the_record_conflicted():
    tasks = [_task("a", "p1", "done"), _task("i", "integrate", "ready")]
    assert lr.resolved_conflict(_record(), "conflict", tasks) is False
    assert rederived_state("conflict", True) is None


@pytest.mark.parametrize("state", ["building", "assembled", "pr_open"])
def test_only_a_conflicted_record_resolves(state):
    assert lr.resolved_conflict(_record(state=state), "merged", [_task("a", "p1", "done")]) is False
