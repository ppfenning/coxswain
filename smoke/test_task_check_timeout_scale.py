"""`COX_SMOKE_TIMEOUT_SCALE`, end to end, on the task gate: a worker's own factor on a task check's timeout.

The repository's task level is one check that sleeps 4 seconds under a `# timeout: 2` mark. With the variable unset
the check is killed at 2 seconds and the task is quarantined. With the variable at 3 the same check has 6 seconds and
passes. The real `cox worker` and its lane run both, as in `test_smoke_timeout_scale.py`; the scripted runner stands
in for the model. The lane stores each task's `checks` step (name, passed, outcome), which keeps the unscaled name.
"""

from __future__ import annotations

import json

from harness.lane_smoke import SCALE_VAR
from smoke import test_phase_lane as lanes
from smoke.test_phase_lane import Worker, _answers, _owner, _row, _run_log

lane_machine = lanes.lane_machine  # the machine these tests request, as a fixture of this module too

SLEEP_S, MARK_S = 4, 2  # the check needs more than its mark and less than the mark times 3
CHECK = f"sleep {SLEEP_S}"
SUITE = "./bin/pytest -q -rs smoke"  # a whole-smoke command; the repository's `bin/pytest` stands in for the suite


def _slow_task_level(sandbox, repo, launchable) -> None:
    """The repository's task level: one check that sleeps `SLEEP_S` seconds, under a `# timeout: MARK_S` mark."""
    (repo.path / ".agent-checks").write_text(f"# level: task\n{CHECK} # timeout: {MARK_S}\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the task level")
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))


def _slow_results(sandbox, run_id: str, name: str = CHECK) -> list[dict]:
    """The named check's result in each stored task `checks` step of the run, named by its unscaled command."""
    rows = _owner(sandbox, "SELECT result_json::text FROM step_results WHERE run_id = %s AND kind = 'checks' "
                           "ORDER BY step", args=(run_id,))[0]
    return [c for (text,) in rows for c in json.loads(text)["checks"] if c["name"] == name]


def test_a_task_check_slower_than_its_timeout_mark_quarantines_the_task_with_no_scale_set(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _slow_task_level(sandbox, repo, launchable)
    Worker(sandbox, {k: v for k, v in env.items() if k != SCALE_VAR}, "once", "--name", name).finished()

    run_id = _row(sandbox)["run_id"]
    slow = _slow_results(sandbox, run_id)
    assert slow and all((r["passed"], r["outcome"]) == (False, "timed_out") for r in slow), slow
    log = _run_log(sandbox, run_id)
    assert f"harness fault: check '{CHECK}' timed out after {MARK_S}s" in log, log
    assert "not rolled up: harness fault" in log, log


def test_the_same_task_check_passes_when_the_worker_scales_its_timeouts_by_three(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _slow_task_level(sandbox, repo, launchable)
    Worker(sandbox, {**env, SCALE_VAR: "3"}, "once", "--name", name).finished()

    row = _row(sandbox)
    slow = _slow_results(sandbox, row["run_id"])
    assert len(slow) == 3 and all((r["passed"], r["outcome"]) == (True, "passed") for r in slow), slow
    log = _run_log(sandbox, row["run_id"])
    assert "timed out" not in log and "not rolled up" not in log, log
    assert (row["state"], row["outcome"]) == ("finished", "approved"), row


def test_a_phase_smoke_mark_below_the_default_never_shortens_a_whole_smoke_task_check(lane_machine):
    """The task level lists a whole-smoke command with no mark; the phase level lists it under a lowered mark of 2
    seconds. The task check takes the larger of the two, so the stand-in suite that sleeps 4 seconds keeps the 600 s
    default and passes, with no scale set. The phase smoke itself still runs under its own 2 second mark."""
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    shim = repo.path / "bin" / "pytest"
    shim.parent.mkdir()
    shim.write_text(f"#!/bin/sh\nsleep {SLEEP_S}\n", encoding="utf-8")
    shim.chmod(0o755)
    (repo.path / ".agent-checks").write_text(
        f"# level: task\n{SUITE}\n# level: phase\n{SUITE} # timeout: {MARK_S}\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks", "bin/pytest")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the task and phase levels")
    sandbox.git(repo.path, "push", "--quiet", "origin", f"main:refs/heads/{lanes.INIT}")  # the lane's tree has the shim
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
    Worker(sandbox, {k: v for k, v in env.items() if k != SCALE_VAR}, "once", "--name", name).finished()

    run_id = _row(sandbox)["run_id"]
    suite = _slow_results(sandbox, run_id, SUITE)
    assert len(suite) == 3 and all((r["passed"], r["outcome"]) == (True, "passed") for r in suite), suite
    log = _run_log(sandbox, run_id)
    assert "checks:timeouts" not in log and "timed out after 600s" not in log, log


PHASE_MARK_S = 2400  # the phase smoke's mark: the figure a whole-smoke task check takes


def _whole_smoke_levels(sandbox, repo, launchable) -> None:
    """The task level runs the smoke directory whole with no mark; the phase level runs it under `PHASE_MARK_S`. The
    repository holds a trivial passing test file there, and `bin/pytest` stands in for the runner and passes at once."""
    shim = repo.path / "bin" / "pytest"
    shim.parent.mkdir()
    shim.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    shim.chmod(0o755)
    trivial = repo.path / "smoke" / "test_trivial.py"
    trivial.parent.mkdir(exist_ok=True)
    trivial.write_text("def test_it_passes():\n    assert True\n", encoding="utf-8")
    (repo.path / ".agent-checks").write_text(
        f"# level: task\n{SUITE}\n# level: phase\n{SUITE} # timeout: {PHASE_MARK_S}\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks", "bin/pytest", "smoke/test_trivial.py")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the task and phase levels")
    sandbox.git(repo.path, "push", "--quiet", "origin", f"main:refs/heads/{lanes.INIT}")  # the lane's tree has the shim
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))


def _timeouts_rows(sandbox, run_id: str) -> list[str]:
    """The `checks:timeouts` evidence rows of the run's tasks, which the lane writes to the run log as it reads them."""
    return [line for line in _run_log(sandbox, run_id).splitlines() if ": checks:timeouts: " in line]


def test_a_whole_smoke_task_check_names_the_phase_smokes_timeout_in_its_timeouts_row(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _whole_smoke_levels(sandbox, repo, launchable)
    Worker(sandbox, {k: v for k, v in env.items() if k != SCALE_VAR}, "once", "--name", name).finished()

    rows = _timeouts_rows(sandbox, _row(sandbox)["run_id"])
    given = f"check {SUITE!r} took the smoke suite's timeout and got {PHASE_MARK_S} seconds"
    assert len(rows) == 3 and all(given in r for r in rows), rows


def test_the_workers_factor_multiplies_the_phase_smokes_timeout_in_the_row(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _whole_smoke_levels(sandbox, repo, launchable)
    Worker(sandbox, {**env, SCALE_VAR: "3"}, "once", "--name", name).finished()

    rows = _timeouts_rows(sandbox, _row(sandbox)["run_id"])
    given = f"check {SUITE!r} took the smoke suite's timeout and got {PHASE_MARK_S * 3} seconds"
    assert len(rows) == 3 and all(given in r and "scaled by 3" in r for r in rows), rows
