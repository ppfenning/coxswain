"""A second phase smoke timeout on one worker, end to end: it is the host's fault, not the phase's.

The repository's phase level is one check that sleeps 4 seconds under a `# timeout: 2` mark, so the smoke of a lane
times out on the worker (`test_smoke_timeout_scale.py`'s machine). With one timeout on that worker the phase goes back
with its attempt counted. With an earlier timed-out smoke row of the phase on the same worker already in the store, the
second timeout releases the claim with no attempt counted, and the worker stops advertising the repository
(`phase_pick.smoke_host_fault`, `worker.lane_outcome`). The real `cox worker` and its lane run both; the scripted
runner stands in for the model.
"""

from __future__ import annotations

import json

from harness.lane_smoke import SCALE_VAR
from smoke import test_phase_lane as lanes
from smoke.test_phase_lane import INITIATIVE, PHASE, Worker, _answers, _owner, _row, _run_log
from smoke.test_smoke_timeout_scale import _slow_phase_level

lane_machine = lanes.lane_machine  # the machine these tests request, as a fixture of this module too

EARLIER = {"tip": "earlier", "cmds": ["sleep 4"], "reason": "the phase smoke failed: sleep timed out",
           "harness_fault": True, "reusable": False,
           "checks": [{"name": "sleep", "passed": False, "outcome": "timed_out", "exit_code": None}]}


def _earlier_timeout(sandbox, host: str) -> None:
    """A smoke row an earlier run of the phase wrote at another tip on `host`, whose one check timed out."""
    columns = ("run_id, step, initiative, phase, task_id, kind, round, ok, verdict, subject_sha, worker, claim_epoch, "
               "started_at, finished_at, cost_usd, result_json, artifacts_json")
    _owner(sandbox, f"INSERT INTO step_results ({columns}) VALUES (%s, 'phase/smoke/1', %s, %s, '', 'smoke', 1, 0, "
                    "'failed', 'earlier', %s, 1, '2026-12-01T00:00:00Z', '2026-12-01T00:00:01Z', 0.0, %s, '[]')",
           args=(f"{INITIATIVE}.{PHASE}-0", INITIATIVE, PHASE, host, json.dumps({**EARLIER, "host": host})))


def test_a_second_smoke_timeout_on_this_worker_releases_the_claim_unspent_and_sets_the_repo_aside(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _slow_phase_level(sandbox, repo, launchable)
    _earlier_timeout(sandbox, name)
    said = Worker(sandbox, {k: v for k, v in env.items() if k != SCALE_VAR}, "once", "--name", name).finished()

    row = _row(sandbox)
    assert (row["state"], row["outcome"], row["claim_epoch"], row["attempts"]) == ("ready", "", 1, 0), (row, said)
    assert "the phase smoke timed out 2 times on this machine" in row["reason"], row
    assert "released for a retry in 0s (no attempt counted)" in said, said
    assert f"{name} stops advertising repo:app (machine)" in said, said
    assert "timed out after 2s" in _run_log(sandbox, row["run_id"])


def test_a_smoke_that_fails_on_a_network_error_releases_the_claim_with_its_attempt_refunded(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    line = "curl: (6) Could not resolve host: example.test"
    (repo.path / ".agent-checks").write_text(f"# level: phase\nsh -c 'echo {line}; exit 1'\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the phase level")
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
    said = Worker(sandbox, {k: v for k, v in env.items() if k != SCALE_VAR}, "once", "--name", name).finished()

    row = _row(sandbox)
    assert (row["state"], row["outcome"], row["attempts"]) == ("ready", "", 0), (row, said)
    assert "failed on a network error" in row["reason"], row
    assert "no attempt counted" in said, said


def test_a_first_smoke_timeout_on_this_worker_still_counts_its_attempt(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    _slow_phase_level(sandbox, repo, launchable)
    said = Worker(sandbox, {k: v for k, v in env.items() if k != SCALE_VAR}, "once", "--name", name).finished()

    row = _row(sandbox)
    assert (row["state"], row["claim_epoch"], row["attempts"]) == ("ready", 1, 1), (row, said)
    assert "no attempt counted" not in said and "stops advertising" not in said, said
