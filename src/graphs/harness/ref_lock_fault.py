"""Whether a launch's output reports git's `cannot lock ref` failure from a routing fetch: two lanes fetching one checkout
at once, the harness's fault and not the phase's."""

from __future__ import annotations


def is_ref_lock_text(output: str) -> bool:
    """True when git's output says a ref was locked or raced: `cannot lock ref`, or git 2.53's `fetching ref ... failed: reference already exists`."""
    text = output.lower()
    return "cannot lock ref" in text or ("fetching ref" in text and "failed: reference already exists" in text)


def is_ref_lock_fault(output: str) -> bool:
    """A bare ref-lock text is not enough: another git command in the launch can print it for a reason the phase owns."""
    return "routing: git fetch" in output.lower() and is_ref_lock_text(output)
