"""A phase that ends on a task no run rolled up says why: the task's own last failed step, through the real worker.

A single-task phase once spent its three attempts and failed with only "tasks not rolled up: <task>", so a builder
failure could not be told from a harness fault without the run logs. Here the real `cox worker` claims the phase, t1
has no scripted build and fails, and the claim goes back with the failed step in its reason, read from the store by
the worker's own lane-end wiring (`worker_ports.build`).
"""

from __future__ import annotations

import pytest

from runner.scripted import TREE
from smoke import plan
from smoke import test_phase_lane as lanes

Worker, _answers, _row = lanes.Worker, lanes._answers, lanes._row

lane_machine = lanes.lane_machine  # the machine this test requests, as a fixture of this module too


def test_a_phase_whose_task_did_not_build_says_that_task_s_failed_step_in_its_reason(lane_machine):
    sandbox, _repo, name, env, _init_sha, launchable = lane_machine
    launchable.scripted(_answers({"t2": 1}))  # t1 has no scripted build, so it fails; t3 needs it and never starts
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    assert row["reason"].startswith("tasks not rolled up: t1 (build failed: "), (row, out)
    assert row["reason"].split("build failed: ", 1)[1].strip(" )"), row
    assert (row["state"], row["attempts"]) == ("ready", 1), row


HANG = "test ! -e notes/t1.txt || sleep 30"  # t1's task check outlasts its 2 s mark; t2's passes at once


def test_a_phase_whose_task_check_timed_out_goes_back_ready_with_its_attempt_refunded_and_says_why(lane_machine):
    """t1's task check times out, a harness fault (`checks.quarantine_reason`): the claim goes back with t1's fault
    in its reason and no attempt spent. t3, which needs t1, never starts and does not stand in the refund's way."""
    sandbox, repo, name, env, _init_sha, launchable = lane_machine
    (repo.path / ".agent-checks").write_text(f"# level: task\n{HANG} # timeout: 2\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the task level")
    launchable.scripted(_answers({"t1": 1, "t2": 1}))
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    fault = f"t1 (checks failed: harness fault: check '{HANG}' timed out after 2s); t3"
    assert row["reason"] == f"tasks not rolled up: {fault} [lost lanes refunded: 1]", (row, out)
    assert (row["state"], row["attempts"]) == ("ready", 0), row


@pytest.mark.parametrize("lane_machine", [(("t1", ""),)], indirect=True)
def test_a_single_task_phase_whose_build_changed_nothing_spends_its_attempt_and_says_patch_empty(lane_machine):
    """The cause of two of the four phases that failed on "tasks not rolled up" (p1-b and stick, 2026-12-02): every
    run's build row of the one task was `{"error": "node 'build' patch_empty: ..."}`. A build that changed nothing is
    the task's outcome, not a harness fault, so the claim spends its attempt, and the reason now says why."""
    sandbox, _repo, name, env, _init_sha, launchable = lane_machine
    empty = {"patch": "", "summary": "nothing to change", "files_touched": [], "commands_run": []}
    launchable.scripted({**_answers({}), "build@t1": empty, TREE: True})  # built in its tree, as Claude Code builds
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    assert row["reason"].startswith("tasks not rolled up: t1 (build failed: node 'build' patch_empty: "), (row, out)
    assert (row["state"], row["attempts"]) == ("ready", 1), row


SEAM = plan.new_file_patch("tests/test_t1.py", 'monkeypatch.setattr(app, "x", 1)')  # the H10 clean check refuses it


@pytest.mark.parametrize("lane_machine", [(("t1", ""),)], indirect=True)
def test_a_single_task_phase_whose_build_was_stopped_before_its_handoff_says_why_and_spends_its_attempt(lane_machine):
    """unstick-2 and -3 (2026-12-02) ended on a passing build row and no other: the build had been stopped at its
    checkpoint ("the build could not be put into shape"), and the lane wrote that nowhere. A build the clean check
    stops is the same path: its build row now fails with the stop, and the builder's stop spends the attempt."""
    sandbox, _repo, name, env, _init_sha, launchable = lane_machine
    seam = {"patch": SEAM, "summary": "built", "files_touched": ["tests/test_t1.py"], "commands_run": []}
    launchable.scripted({**_answers({}), "build@t1": seam, TREE: True})
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    assert row["reason"].startswith("tasks not rolled up: t1 (build failed: clean check: "), (row, out)
    assert "H10" in row["reason"], row
    assert (row["state"], row["attempts"]) == ("ready", 1), row
