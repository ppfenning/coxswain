"""Whether a launch's or a check's output reports a network error: the machine's link, not the work, failed."""

from __future__ import annotations

# A bare "unable to access" is not here: git prints it for a 403 or a certificate failure too, and those are real faults.
MARKERS = (
    "Could not resolve host",
    "Temporary failure in name resolution",
    "Name or service not known",
    "Connection refused",
    "Connection timed out",
    "Failed to connect to",
    "Operation timed out",
    "Network is unreachable",
)


def is_network_error(output: str) -> bool:
    return any(marker in output for marker in MARKERS)
