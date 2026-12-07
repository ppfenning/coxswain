"""Whether a launch's output reports git's `cannot lock ref` failure from a routing fetch: two lanes fetching one checkout
at once, the harness's fault and not the phase's."""

from __future__ import annotations

# Git's own words for a ref it could not lock, lowercase. `agent_tools.git_fetch_lock` matches the same text on raw git output.
REF_LOCK_TEXT = "cannot lock ref"

# Lowercase substrings, all of which must be in the lowercased output. A bare ref-lock text is not enough: another git
# command in the launch can print it for a reason the phase owns.
MARKERS = (
    "routing: git fetch",
    REF_LOCK_TEXT,
)


def is_ref_lock_fault(output: str) -> bool:
    text = output.lower()
    return all(marker in text for marker in MARKERS)
