"""Whether a phase holds tasks and every one of them was dropped."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

REASON = "every task of the phase was dropped"  # `phase_pick.verdict`'s reason for the same phase, said once


def phase_all_dropped(rows: Sequence[Mapping[str, object]], phase: str) -> bool:
    """Pure. True when `phase` has at least one row among `rows` (one initiative's tasks, each with `phase` and
    `state`) and every such row is `dropped`. A phase with no row is False: it is unknown, not dropped."""
    states = [row.get("state") for row in rows if row.get("phase") == phase]
    return bool(states) and all(state == "dropped" for state in states)
