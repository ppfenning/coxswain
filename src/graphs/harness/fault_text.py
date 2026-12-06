"""Leaf definitions of the harness-fault wording. Imports nothing, so pure modules can read it."""

from __future__ import annotations

HARNESS_FAULT_PREFIX = "harness fault:"


def check_fault(name: str, outcome: str, error: str) -> str:
    """Pure. Why a check that timed out (`outcome`) or could not run failed: its own timeout line, else that it could
    not run; what `checks.quarantine_reason` says and a `checks` step row keeps (`store_steps`)."""
    return error if outcome == "timed_out" else f"{HARNESS_FAULT_PREFIX} check '{name}' could not run: {error}"
