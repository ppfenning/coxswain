"""A phase that ends on a task no run rolled up says why: the task's own last failed step, through the real worker.

A single-task phase once spent its three attempts and failed with only "tasks not rolled up: <task>", so a builder
failure could not be told from a harness fault without the run logs. Here the real `cox worker` claims the phase, t1
has no scripted build and fails, and the claim goes back with the failed step in its reason, read from the store by
the worker's own lane-end wiring (`worker_ports.build`).
"""

from __future__ import annotations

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
