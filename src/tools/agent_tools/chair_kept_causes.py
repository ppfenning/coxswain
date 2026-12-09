"""The needs_chair causes the chair's actions window keeps at any age, and the filter that keeps them.

Most needs_chair rows are read only within the window (`chair_read_stale.ACTIONS_WINDOW_DAYS`), so an old one is dead
weight in every worker's kept window. These causes have a reader that looks past it:

- idle_stall, deferred_land_deadlock, idle_ready: the open idle-stall item (`chair_read_idle_open.open_idle_stall`).
- decompose_stalled, decompose_missing_idea, decompose_queued_after_rows, stale_checkout, held_file, relaunch_loop:
  the dedupe keys a chair fact carries, so an item reported once is not reported again (`chair_facts_derive`).
- no_run: the no-run streak since a task's last land or requeue (`chair_facts_derive`).

Why no_run is kept at any age: `chair_facts_derive.no_run_streaks_from_actions` counts the distinct `ts` of an
initiative's no_run rows since the task's last landed hold or `requeue_task` row, and nothing else bounds that span. A
task stuck for more than the window has its older no_run rows inside the span, so dropping them would lower its
streak. The reader needs every old row, not only the newest per (target, cause). The old no_run rows are therefore
unbounded, and they are the remaining memory cost of this window. Their share of the old rows has not been measured.

Why the dedupe-key causes are kept at any age: each reader builds the set of keys already reported, and a key absent
from the set is reported again. The keys come from fields of the row's `action_json`, not from its `target` column:
`decompose_stalled_keys` (initiative and run), `decompose_misses_reported_keys` (intake and fingerprint),
`queued_after_rows_keys` (intake and run), `stale_checkout_keys` (host and repo), `held_file_keys` (path and blob) and
`relaunch_loop_keys` (the two runs named in the reason). Each reader needs every old row. The belief that the newest
row per (target, cause) carries every key is wrong, because two rows of one target can hold two keys. These old rows
also stay unbounded and are part of the remaining memory cost.

The cause lives in `action_json`, read with `->>`, which Postgres and SQLite both accept. The window's SQL is the one
filter: the chair keeps what that statement returns, so there is no second copy of the rule in Python to drift.

One cache per host was considered and not built. Each queue worker is its own process (`cox chair worker --kind K`,
`chair_queue`), so the workers cannot share an `ActionsCache`. It stays per process, and the bound above is what cuts
the memory. The belief that the workers share one process, and so one cache, is wrong."""

from agent_tools.chair_types import DEADLOCK_CAUSE, HELD_FILE_CAUSE, STALE_CHECKOUT_CAUSE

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
