"""Leaf definitions of the harness-fault wording. Imports nothing, so pure modules can read it."""

from __future__ import annotations

HARNESS_FAULT_PREFIX = "harness fault:"

MERGE_NOT_ATTEMPTED = "the merge into the phase branch was not attempted"
MERGE_REFUSED = "the merge into the phase branch was refused or conflicted"
MERGE_ADDED_NOTHING = "the merge added nothing to the phase branch"
MERGE_STAGE_WHYS: tuple[str, str, str] = (MERGE_NOT_ATTEMPTED, MERGE_REFUSED, MERGE_ADDED_NOTHING)

MERGE_STAGE_REASON = f"{HARNESS_FAULT_PREFIX} work not on a surviving branch:"
END_OF_RUN_REASON = f"{HARNESS_FAULT_PREFIX} work not on a surviving branch at the end of the run:"
SURVIVING_BRANCH_CAUSE: tuple[str, str] = ("harness", "work not on a surviving branch")


def check_fault(name: str, outcome: str, error: str) -> str:
    """Pure. Why a check that timed out (`outcome`) or could not run failed: its own timeout line, else that it could
    not run; what `checks.quarantine_reason` says and a `checks` step row keeps (`store_steps`)."""
    return error if outcome == "timed_out" else f"{HARNESS_FAULT_PREFIX} check '{name}' could not run: {error}"
