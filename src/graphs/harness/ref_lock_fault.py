"""Whether a launch's output reports git's `cannot lock ref` failure from a routing fetch: two lanes fetching one checkout
at once, the harness's fault and not the phase's."""

from __future__ import annotations

# Lowercase substrings, all of which must be in the lowercased output. A bare "cannot lock ref" is not enough: another git
# command in the launch can print it for a reason the phase owns.
MARKERS = (
    "routing: git fetch",
    "cannot lock ref",
)


def is_ref_lock_fault(output: str) -> bool:
    text = output.lower()
    return all(marker in text for marker in MARKERS)
