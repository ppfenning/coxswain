"""Leaf definitions of the harness-fault wording. Imports nothing, so pure modules can read it."""

from __future__ import annotations

HARNESS_FAULT_PREFIX = "harness fault:"

MERGE_NOT_ATTEMPTED = "the merge into the phase branch was not attempted"
MERGE_REFUSED = "the merge into the phase branch was refused or conflicted"
MERGE_ADDED_NOTHING = "the merge added nothing to the phase branch"
# Wrong belief: a refused or conflicted merge is a harness fault that refunds the attempt. No run log shows one. The four
# phases that failed on "tasks not rolled up" (2026-12-02) ended on `patch_empty`, `handoff incomplete`, a failing check
# and a build out of budget, none of them a merge. A conflict is already `("harness", "merge conflict")` in
# `epic_execute`, an `infra` quarantine that spends its attempt, so `MERGE_REFUSED` stays out of this tuple.
# `MERGE_NOT_ATTEMPTED` and `MERGE_ADDED_NOTHING` have no run-log line either. They stay because the build, its checks and
# its review had all passed before the merge, so work missing from the phase branch was lost by the harness. Their only
# evidence is `test_epic_store_authority_write.py::test_a_merge_added_nothing_refusal_records_a_non_counting_fault_row_and_leaves_the_task_ready`
# and `test_worker.py::test_a_task_with_no_failed_step_row_falls_back_to_its_attempt_and_a_harness_fault_is_refunded`.
# The phase lane (`phase_lane`, what `cox worker` runs) never reaches this stage, which is `run_epic`'s `merge_stack`.
MERGE_STAGE_WHYS: tuple[str, str] = (MERGE_NOT_ATTEMPTED, MERGE_ADDED_NOTHING)

MERGE_STAGE_REASON = f"{HARNESS_FAULT_PREFIX} work not on a surviving branch:"
END_OF_RUN_REASON = f"{HARNESS_FAULT_PREFIX} work not on a surviving branch at the end of the run:"
SURVIVING_BRANCH_CAUSE: tuple[str, str] = ("harness", "work not on a surviving branch")


def check_fault(name: str, outcome: str, error: str) -> str:
    """Pure. Why a check that timed out (`outcome`) or could not run failed: its own timeout line, else that it could
    not run; what `checks.quarantine_reason` says and a `checks` step row keeps (`store_steps`)."""
    return error if outcome == "timed_out" else f"{HARNESS_FAULT_PREFIX} check '{name}' could not run: {error}"
