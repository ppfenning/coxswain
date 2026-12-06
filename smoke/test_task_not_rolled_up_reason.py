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
    """A build that changed nothing is the task's outcome, so the claim spends its attempt and the reason says why.

    The four phases that failed on "tasks not rolled up" (2026-12-02), as their step rows stood in the store when
    they were read (commits aa013573d and 3bc9748fb quote them; the run logs were not re-read for this test):
    - p1-b-1..3, task ...-drop-per-test-xdg-clearing-in-install-cli-tests, build, ok 0:
      {"error": "node 'build' patch_empty: the scratch tree has no changes to show for it"}
    - stick-1..3, task ...-worker-reopen-force, build, ok 0: the same row
    - unstick-1, task ...-noop-phase-merge, handoff, ok 0, incomplete:
      {"missing": ["No passing run of smoke/test_lander_noop_phase.py. ..."]}; unstick-2 and -3, a passing build row
      {"patch_ok": true, "quarantine": "", "changed_lines": 176, "files_touched": []}, stopped at the checkpoint
      (the next test)
    - p1-named-1..5, task ...-smoke-row-names-failures, checks, ok 0:
      "FAILED tests/test_check_levels.py::test_this_repositorys_file_names_the_three_levels"
    Only patch_empty could be the harness's: `epic_phase` calls it a stale base when a surface of the task is absent
    from the tree (`test_a_patch_empty_build_whose_surface_is_absent_is_stale_base`). The task of p1-b and stick was
    settled on main by #1372, so its surfaces existed (`test_a_patch_empty_build_whose_files_all_exist_stays_no_work`):
    that build needed no change, which is the task's outcome. The other two runs failed on the builder's own output.
    This test scripts the empty patch itself, so it shows the path, not the cause."""
    sandbox, _repo, name, env, _init_sha, launchable = lane_machine
    empty = {"patch": "", "summary": "nothing to change", "files_touched": [], "commands_run": []}
    launchable.scripted({**_answers({}), "build@t1": empty, TREE: True})  # built in its tree, as Claude Code builds
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    assert row["reason"].startswith("tasks not rolled up: t1 (build failed: node 'build' patch_empty: "), (row, out)
    assert (row["state"], row["attempts"]) == ("ready", 1), row


@pytest.mark.parametrize("lane_machine", [(("t1", ""),)], indirect=True)
def test_a_single_task_phase_reaches_no_merge_stage_fault_and_t1_lands_on_the_phase_branch(lane_machine):
    """The merge-stage refund cannot be driven through the real `cox worker`, so this shows the nearest real path.

    `epic_batch.quarantine_task` writes the `infra` attempt for `MERGE_STAGE_REASON` only when `epic_execute` runs
    `merge_stack` and `state_move`, which is `run_epic`'s driver. `cox worker` runs `phase_lane`, which rolls a task up
    with `lane_rollup` and never calls either, so no scripted build makes it say "work not on a surviving branch".
    The branch stays covered by `test_epic_store_authority_write.py` and `test_worker.py`, with literal inputs.
    Here t1 builds and merges into the phase branch for real: its commit is on origin, the reason carries no merge-stage
    fault and no attempt is refunded."""
    sandbox, repo, name, env, _init_sha, launchable = lane_machine
    launchable.scripted(_answers({"t1": 0}))
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    assert "work not on a surviving branch" not in (row["reason"] or ""), (row, out)
    assert (row["state"], row["outcome"], row["attempts"]) == ("finished", "approved", 1), (row, out)
    assert [c["task"] for c in lanes._commits(sandbox, repo.origin)] == ["t1"]


SEAM = plan.new_file_patch("tests/test_t1.py", 'monkeypatch.setattr(app, "x", 1)')  # the H10 clean check refuses it


@pytest.mark.parametrize("lane_machine", [(("t1", ""),)], indirect=True)
def test_a_single_task_phase_whose_build_was_stopped_before_its_handoff_says_why_and_spends_its_attempt(lane_machine):
    """unstick-2 and -3 (2026-12-02) ended on a passing build row and no other: the build had been stopped at its
    checkpoint ("the build could not be put into shape"), and the lane wrote that nowhere. The store held, for both,
    node_calls build ok 0 with summary.result "error_max_budget_usd" (50 and 47 turns), and for -3 a checkpoint of
    "decision": "revise", "reason": "re-scope: partial work touches src/tools/agent_tools/lander.py outside the
    task's surfaces". The builder ran out of budget; neither a stale base nor an uncaptured tree shows in those rows,
    so the stop spends the attempt. This test drives a different stop through the same path, the clean check (H10):
    a build stopped before its handoff has a failing build row that keeps the stop."""
    sandbox, _repo, name, env, _init_sha, launchable = lane_machine
    seam = {"patch": SEAM, "summary": "built", "files_touched": ["tests/test_t1.py"], "commands_run": []}
    launchable.scripted({**_answers({}), "build@t1": seam, TREE: True})
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    assert row["reason"].startswith("tasks not rolled up: t1 (build failed: clean check: "), (row, out)
    assert "H10" in row["reason"], row
    assert (row["state"], row["attempts"]) == ("ready", 1), row
