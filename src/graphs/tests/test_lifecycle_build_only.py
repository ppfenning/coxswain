"""The lifecycle graph's build-only mode, the phase lane's task build: plan and build, never a review of any kind; and
the scripted runner's per-task answers, which let parallel tasks each get their own build."""

from graphs.delivery import lifecycle_propose
from harness import phase_pick
from runner import ScriptedRunner

PASSED = phase_pick.SmokeSeen(True, "")  # the ended lane's smoke, as `worker.lane_facts` reads it: passed


def _args(cartridge, ticket="t1", **extra):
    return {"run_id": f"run-1:{ticket}", "date": "2026-11-20", "ticket": ticket, "cartridge": cartridge,
            "work_item": True, "build_only": True, **extra}


def test_a_build_only_run_plans_and_builds_and_calls_no_reviewer(cartridge, plan_response, build_response):
    # No reviewer is scripted: a review, adversary or arbitration call would raise, failing the run.
    runner = ScriptedRunner({"plan": plan_response, "build": build_response})
    result = lifecycle_propose.run(_args(cartridge), runner)
    assert result["build_only"] is True and result["build_stopped"] is None
    assert result["build"]["patch"] == build_response["patch"] and result["proposals"] == []
    assert [c["role"] for c in runner.calls] == ["plan", "build"]


def test_parallel_tasks_each_get_their_own_build_answer_whatever_order_they_ask_in(cartridge, plan_response, build_response):
    other = {**build_response, "summary": "the second task's own"}
    runner = ScriptedRunner({"plan": plan_response, "build": build_response, "build@t2": other})
    second = lifecycle_propose.run(_args(cartridge, "t2"), runner)
    first = lifecycle_propose.run(_args(cartridge, "t1"), runner)
    assert (first["build"]["summary"], second["build"]["summary"]) == (build_response["summary"], other["summary"])


def test_a_lane_verdict_comes_from_the_review_round_then_from_the_roll_ups():
    approved = phase_pick.lane_verdict(["t1"], [], (2, "approve"), 1, smoke=None)
    assert (approved.kind, approved.outcome) == ("ack", "approved")
    quarantined = phase_pick.lane_verdict(["t1"], ["t1"], (1, "quarantine"), 1, smoke=PASSED, reason="goal missed")
    assert (quarantined.outcome, quarantined.reason) == ("quarantined", "the phase review quarantined it in round 1: goal missed")
    # L6: nothing is parked `built`; a lane whose review loop did not finish the phase is retried, its claim counted.
    unreviewed = phase_pick.lane_verdict(["t1", "t2"], ["t1", "t2"], None, 2, smoke=PASSED)
    assert (unreviewed.kind, unreviewed.refund) == ("retry", False) and "before its review finished" in unreviewed.reason
    assert phase_pick.lane_verdict(["t1"], ["t1"], (1, "revise"), 2, smoke=PASSED).kind == "retry"
    assert phase_pick.lane_verdict(["t1"], ["t1"], (2, "reopened"), 1, smoke=PASSED).kind == "retry"  # an old episode's
    out = phase_pick.lane_verdict(["t1"], ["t1"], (1, "revise"), phase_pick.MAX_ATTEMPTS, smoke=PASSED)
    assert (out.kind, out.outcome) == ("quarantine", "failed")
    left = phase_pick.lane_verdict(["t1", "t2"], ["t1"], None, 1, smoke=PASSED)
    assert (left.kind, left.refund, left.reason) == ("retry", False, "tasks not rolled up: t2")
    spent = phase_pick.lane_verdict(["t1", "t2"], ["t1"], None, phase_pick.MAX_ATTEMPTS, smoke=PASSED)
    assert (spent.kind, spent.outcome) == ("quarantine", "failed")
    assert phase_pick.lane_verdict([], [], None, 1, smoke=PASSED).reason == "the phase has no tasks in the store"


def test_a_failed_smoke_is_never_parked_built_and_a_real_failure_finishes_the_phase_failed_at_once():
    # A retry would run the same commands on the same tip: the phase finishes failed, for the operator, on attempt 1.
    failed = phase_pick.SmokeSeen(False, "the phase smoke failed: configured check failed: wiring")
    done = phase_pick.lane_verdict(["t1", "t2"], ["t1", "t2"], None, 1, smoke=failed)
    assert (done.kind, done.outcome, done.reason) == ("quarantine", "failed", failed.reason)
    # A lane that ended before its smoke ran is not parked either: the next claim runs it.
    unrun = phase_pick.lane_verdict(["t1"], ["t1"], None, 1, smoke=None)
    assert (unrun.kind, unrun.reason) == ("retry", "every task rolled up, but the lane ended before the phase smoke ran")
    # The review round still decides over any smoke.
    assert phase_pick.lane_verdict(["t1"], ["t1"], (1, "approve"), 1, smoke=failed).kind == "ack"


def test_a_smoke_that_could_not_run_goes_back_to_the_queue_once_and_a_second_at_that_tip_finishes_it_failed():
    why = "the phase smoke failed: harness fault: check 'smoke' could not run: docker: not found"
    first = phase_pick.lane_verdict(["t1"], ["t1"], None, 1, smoke=phase_pick.SmokeSeen(False, why, faults=1))
    assert (first.kind, first.reason, first.refund, first.wait_s) == ("retry", why, False, phase_pick.backoff_s(1))
    second = phase_pick.lane_verdict(["t1"], ["t1"], None, 2, smoke=phase_pick.SmokeSeen(False, why, faults=2))
    assert (second.kind, second.outcome) == ("quarantine", "failed")
    assert second.reason == f"the phase smoke could not run 2 times at this tip, the last: {why}"
    # The attempts cap still holds over a first fault.
    capped = phase_pick.lane_verdict(["t1"], ["t1"], None, phase_pick.MAX_ATTEMPTS, smoke=phase_pick.SmokeSeen(False, why, 1))
    assert (capped.kind, capped.outcome) == ("quarantine", "failed")


def test_a_lane_whose_progress_mark_stands_still_is_stalled_and_one_that_moves_is_not():
    seen, stalled = phase_pick.lane_stalled(None, "", 100.0)
    assert (seen, stalled) == (("", 100.0), False)  # no mark yet: the clock starts at the first read
    seen, stalled = phase_pick.lane_stalled(seen, "1", 150.0)
    assert (seen, stalled) == (("1", 150.0), False)
    assert phase_pick.lane_stalled(seen, "1", 150.0 + phase_pick.LANE_STALL_S - 1)[1] is False
    assert phase_pick.lane_stalled(seen, "1", 150.0 + phase_pick.LANE_STALL_S)[1] is True
    assert phase_pick.lane_stalled(("", 0.0), "", phase_pick.LANE_STALL_S)[1] is True  # a lane that never marked


OUTSIDE = "node 'build' patch_outside_scratch: the reported patch is not in the scratch tree and does not apply to it"


def test_a_revision_that_did_not_roll_up_is_the_reason_not_the_smoke_before_its_round():
    # E1, 2026-11-21: the revision's build failed, and the phase finished failed "before the phase smoke ran".
    why = phase_pick.revision_failure([
        {"kind": "plan", "ok": True, "verdict": "done", "result_json": {}},
        {"kind": "build", "ok": False, "verdict": "failed", "result_json": {"error": OUTSIDE}}])
    assert why == f"its build failed: {OUTSIDE}"
    retried = phase_pick.lane_verdict(["t1"], ["t1"], (1, "revise"), 1, smoke=None, revision=why)
    assert (retried.kind, retried.reason) == ("retry", f"review round 1 asked for a revision, which did not roll up: {why}")
    assert retried.wait_s == phase_pick.backoff_s(1)
    smoked = phase_pick.lane_verdict(["t1"], ["t1"], (1, "revise"), 1, smoke=PASSED, revision=why)
    assert smoked.reason == retried.reason  # the passing smoke before round 1 says nothing of why the lane ended
    spent = phase_pick.lane_verdict(["t1"], ["t1"], (1, "revise"), phase_pick.MAX_ATTEMPTS, smoke=None, revision=why)
    assert (spent.outcome, spent.reason) == ("failed", f"{phase_pick.MAX_ATTEMPTS} attempt(s), the last: {retried.reason}")
    # Only a revise round's revision speaks; tasks not rolled up still come first.
    assert phase_pick.lane_verdict(["t1"], ["t1"], (2, "approve"), 1, smoke=None, revision=why).kind == "ack"
    assert phase_pick.lane_verdict(["t1", "t2"], ["t1"], (1, "revise"), 1, smoke=None, revision=why).reason == (
        "tasks not rolled up: t2")


def test_a_revision_failure_reads_the_last_failed_step_or_says_where_the_lane_ended():
    assert phase_pick.revision_failure([]) == "the lane ended before it was built"
    assert phase_pick.revision_failure([{"kind": "build", "ok": 1, "result_json": {}}]) == (
        "the lane ended before it rolled up")
    rows = [{"kind": "build", "ok": 0, "verdict": "failed", "result_json": {"error": "first"}},
            {"kind": "rollup", "ok": 0, "verdict": "conflict", "result_json": {"reason": "does not apply"}}]
    assert phase_pick.revision_failure(rows) == "its rollup failed: does not apply"
    assert phase_pick.revision_failure([{"kind": "checks", "ok": 0, "verdict": "quarantined", "result_json": None}]) == (
        "its checks failed: it was quarantined")
    assert phase_pick.revision_failure([*rows, {"kind": "rollup", "ok": 1, "result_json": {}}]) == ""


def test_a_phase_with_tasks_left_names_each_with_its_last_failure_or_alone_when_none_is_known():
    build = "node 'build' patch_empty: the builder returned no patch"
    one = phase_pick.lane_verdict(["t1", "t2"], ["t1"], None, 1, smoke=None, failures={"t2": f"build failed: {build}"})
    assert (one.kind, one.reason) == ("retry", f"tasks not rolled up: t2 (build failed: {build})")
    # A task with no failure known keeps today's wording, alone or beside one that has.
    assert phase_pick.lane_verdict(["t1", "t2"], ["t1"], None, 1, smoke=None, failures={}).reason == (
        "tasks not rolled up: t2")
    both = phase_pick.lane_verdict(["t1", "t2", "t3"], [], None, 1, smoke=None,
                                   failures={"t1": "checks failed: python .github/check_types.py — 2 errors",
                                             "t3": "handoff failed: handoff incomplete: [tests]"})
    assert both.reason == ("tasks not rolled up: t1 (checks failed: python .github/check_types.py — 2 errors); t2; "
                           "t3 (handoff failed: handoff incomplete: [tests])")
    spent = phase_pick.lane_verdict(["t1"], [], None, phase_pick.MAX_ATTEMPTS, smoke=None, failures={"t1": "x failed: y"})
    assert spent.reason == f"{phase_pick.MAX_ATTEMPTS} attempt(s), the last: tasks not rolled up: t1 (x failed: y)"


def test_each_failure_line_of_the_four_failed_runs_reads_in_parentheses_after_its_task():
    lines = {
        "t-empty": "build failed: node 'build' patch_empty: the builder returned no patch",
        "t-handoff": "handoff failed: handoff incomplete: [tests]",
        "t-check": "checks failed: python .github/check_types.py — 2 errors",
        "t-budget": "build failed: node 'build' spent $2.5012, over budget $2.5000",
    }
    reason = phase_pick._not_rolled_up(list(lines), lines)
    assert reason == "tasks not rolled up: " + "; ".join(f"{task} ({line})" for task, line in lines.items())


def test_an_attempt_failure_is_the_first_line_of_the_latest_reason():
    assert phase_pick.attempt_failure(["old", "work not on a surviving branch: x\nmore"]) == (
        "work not on a surviving branch: x")


def test_a_phase_whose_tasks_left_all_failed_by_the_harness_refunds_its_attempt_up_to_the_cap():
    fault = {"t2": "build failed: harness fault: check 'lint' could not run"}
    assert phase_pick.harness_faulted(fault) == ("t2",)
    first = phase_pick.lane_verdict(["t1", "t2"], ["t1"], None, 2, smoke=None, failures=fault)
    assert (first.kind, first.refund) == ("retry", True)
    assert phase_pick.refunds_of(first.reason)[0] == 1 and "tasks not rolled up: t2 (build failed: harness" in first.reason
    capped = phase_pick.lane_verdict(["t1", "t2"], ["t1"], None, 2, smoke=None, failures=fault,
                                     refunds=phase_pick.LOST_REFUNDS)
    assert (capped.kind, capped.refund) == ("retry", False)
    mixed = phase_pick.lane_verdict(["t1", "t2", "t3"], [], None, 1, smoke=None,
                                    failures={**fault, "t1": "build failed: patch_empty: x"})
    assert mixed.refund is False


def test_a_fault_is_the_text_after_the_step_lead_starting_with_the_prefix_never_the_prefix_quoted_later():
    quoted = {"t2": "checks failed: FAILED tests/test_x.py::test_y - assert 'harness fault: x' == ''"}
    assert phase_pick.harness_faulted(quoted) == ()
    assert phase_pick.lane_verdict(["t1", "t2"], ["t1"], None, 1, smoke=None, failures=quoted).refund is False
    assert phase_pick.harness_faulted({"t2": "harness fault: work not on a surviving branch: x"}) == ("t2",)


def test_a_task_left_with_no_failure_waives_the_refund_check_only_when_it_was_waiting_on_a_faulted_task():
    fault = {"t2": "build failed: harness fault: check 'lint' could not run"}
    waited = phase_pick.lane_verdict(["t1", "t2", "t3"], ["t1"], None, 1, smoke=None, failures=fault, waiting=["t3"])
    assert (waited.kind, waited.refund) == ("retry", True)
    unsaid = phase_pick.lane_verdict(["t1", "t2", "t3"], ["t1"], None, 1, smoke=None, failures=fault)
    assert (unsaid.kind, unsaid.refund) == ("retry", False)


def test_a_task_whose_rows_passed_but_never_rolled_up_says_nothing_and_spends_its_attempt():
    passed = [{"kind": "plan", "ok": 1, "result_json": {}}, {"kind": "build", "ok": 1, "result_json": {}}]
    assert phase_pick.task_failure(passed) == ""
    verdict = phase_pick.lane_verdict(["t1"], [], None, 1, smoke=None, failures={})
    assert (verdict.reason, verdict.refund) == ("tasks not rolled up: t1", False)


def test_a_task_failure_is_its_last_failed_step_trimmed_or_nothing():
    assert phase_pick.task_failure([]) == ""
    rows = [{"kind": "build", "ok": 0, "verdict": "failed", "result_json": {"error": "first"}},
            {"kind": "checks", "ok": 0, "verdict": "failed", "result_json": {"reason": "configured  check\nfailed"}}]
    assert phase_pick.task_failure(rows) == "checks failed: configured check failed"
    assert phase_pick.task_failure([*rows, {"kind": "rollup", "ok": 1, "result_json": {}}]) == ""
    long = [{"kind": "build", "ok": 0, "verdict": "failed", "result_json": {"error": "e" * 500}}]
    assert phase_pick.task_failure(long) == f"build failed: {'e' * 199}…"
    exact = [{"kind": "build", "ok": 0, "verdict": "failed", "result_json": {"error": "e" * 200}}]
    assert phase_pick.task_failure(exact) == f"build failed: {'e' * 200}"
