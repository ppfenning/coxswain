"""`COX_SMOKE_TIMEOUT_SCALE`, end to end: a worker's own factor on the phase smoke's timeouts (`lane_smoke.scale_of`).

The repository's phase level is one check that sleeps 4 seconds under a `# timeout: 2` mark. With the variable unset
the check is killed at 2 seconds, which is a harness fault: the smoke row fails and the lane never reviews. With the
variable at 3 the same check has 6 seconds, the smoke row passes, and the phase is approved. The real `cox worker`
and its lane run both, as in `test_phase_lane.py`; the scripted runner stands in for the model.
"""

from __future__ import annotations

import json

from harness.lane_smoke import SCALE_VAR
from smoke import test_phase_lane as lanes
from smoke.test_phase_lane import INITIATIVE, Worker, _answers, _owner, _row, _run_log, _steps

lane_machine = lanes.lane_machine  # the machine these tests request, as a fixture of this module too

SLEEP_S, MARK_S = 4, 2  # the check needs more than its mark and less than the mark times 3


def _slow_phase_level(sandbox, repo, launchable) -> None:
    """The repository's phase level: one check that sleeps `SLEEP_S` seconds, under a `# timeout: MARK_S` mark."""
    (repo.path / ".agent-checks").write_text(f"# level: phase\nsleep {SLEEP_S} # timeout: {MARK_S}\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the phase level")
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))


def _smoke_result(sandbox, run_id: str) -> tuple[dict, dict]:
    """The run's one `smoke` step row and its `result_json`."""
    (smoke,) = [s for s in _steps(sandbox, run_id) if s["kind"] == "smoke"]
    text = _owner(sandbox, "SELECT result_json::text FROM step_results WHERE run_id = %s AND step = %s",
                  args=(run_id, smoke["step"]))[0][0][0]
    return smoke, json.loads(text)


def test_a_check_slower_than_its_timeout_mark_is_a_harness_fault_smoke_with_no_scale_set(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _slow_phase_level(sandbox, repo, launchable)
    Worker(sandbox, {k: v for k, v in env.items() if k != SCALE_VAR}, "once", "--name", name).finished()

    run_id = _row(sandbox)["run_id"]
    smoke, result = _smoke_result(sandbox, run_id)
    assert (smoke["ok"], result["harness_fault"]) == (0, True), result
    log = _run_log(sandbox, run_id)
    assert f"timed out after {MARK_S}s" in log and "timeouts are scaled" not in log, log
    assert not _owner(sandbox, "SELECT 1 FROM review_rounds WHERE initiative = %s", args=(INITIATIVE,))[0]


def test_the_same_check_passes_when_the_worker_scales_its_timeouts_by_three(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _slow_phase_level(sandbox, repo, launchable)
    Worker(sandbox, {**env, SCALE_VAR: "3"}, "once", "--name", name).finished()

    row = _row(sandbox)
    smoke, result = _smoke_result(sandbox, row["run_id"])
    assert (smoke["ok"], result["harness_fault"], result["reusable"]) == (1, False, True), result
    # the row keeps the unscaled command (beside the `level-workers` check every launchable cartridge carries)
    assert [c for c in result["cmds"] if c.startswith("sleep")] == [f"sleep {SLEEP_S}"], result
    log = _run_log(sandbox, row["run_id"])
    assert "the phase smoke's timeouts are scaled by 3" in log and "timed out" not in log, log
    assert (row["state"], row["outcome"]) == ("finished", "approved"), row
