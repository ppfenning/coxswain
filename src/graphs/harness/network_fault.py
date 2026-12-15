"""Whether a launch's output reports a network error: the machine's link, not the work, failed."""

from __future__ import annotations

# Lowercase substrings, matched against lowercased output. A bare "unable to access" is not here: git prints it for a 403
# or a certificate failure too, and those are real faults.
MARKERS = (
    "could not resolve host",
    "temporary failure in name resolution",
    "name or service not known",
    "connection refused",
    "connection timed out",
    "connection reset",
    "failed to connect to",
    "unable to connect",
    "could not connect",
    "operation timed out",
    "network is unreachable",
    "no route to host",
    "ssh: connect to host",
)


def is_network_error(output: str) -> bool:
    text = output.lower()
    return any(marker in text for marker in MARKERS)
