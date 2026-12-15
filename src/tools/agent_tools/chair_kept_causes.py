"""The needs_chair causes the chair's actions window keeps at any age, and the filter that keeps them.

Most needs_chair rows are read only within the window (`chair_read_stale.ACTIONS_WINDOW_DAYS`), so an old one is dead
weight in every worker's kept window. These causes have a reader that looks past it:

- idle_stall, deferred_land_deadlock, idle_ready: the open idle-stall item (`chair_read_idle_open.open_idle_stall`).
- decompose_stalled, decompose_missing_idea, decompose_queued_after_rows, stale_checkout, held_file, need_dropped,
  relaunch_loop:
  the dedupe keys a chair fact carries, so an item reported once is not reported again (`chair_facts_derive`).
- no_run: the no-run streak since a task's last land or requeue (`chair_facts_derive`).

The cause lives in `action_json`, read with `->>`, which Postgres and SQLite both accept. The window's SQL is the one
filter: the chair keeps what that statement returns, so there is no second copy of the rule in Python to drift.
"""

from __future__ import annotations

from agent_tools.chair_types import DEADLOCK_CAUSE, DROPPED_NEED_CAUSE, HELD_FILE_CAUSE, STALE_CHECKOUT_CAUSE

NEEDS_CHAIR = "needs_chair"
KEPT_CAUSES: frozenset[str] = frozenset({
    "idle_stall",
    DEADLOCK_CAUSE,
    "idle_ready",
    "decompose_stalled",
    "decompose_missing_idea",
    "decompose_queued_after_rows",
    STALE_CHECKOUT_CAUSE,
    HELD_FILE_CAUSE,
    DROPPED_NEED_CAUSE,
    "relaunch_loop",
    "no_run",
})


def kept_needs_sql() -> str:
    """Pure. The clause true for a needs_chair row of a kept cause, with `{p}` bind markers: `kept_needs_params` fills them."""
    marks = ", ".join(["{p}"] * len(KEPT_CAUSES))
    return f"(kind = {{p}} AND action_json ->> 'cause' IN ({marks}))"


def kept_needs_params() -> tuple[str, ...]:
    """Pure. The bind values of `kept_needs_sql`, in its marker order."""
    return (NEEDS_CHAIR, *sorted(KEPT_CAUSES))
