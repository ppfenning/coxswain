"""set_state: record a work item's state, keeping the phase and needs it already has."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from core.workstore import STATES
from harness.store_dialect import Connection, insert_ignore, json_text
from harness.store_read import WorkItemReadRow, work_items
from harness.store_types import WorkItemRecord
from harness.store_write import work_item_row

ABSENT = "<absent>"


@dataclass(frozen=True)
class Mismatch:
    """A compare-and-set that did not apply: `current` is the row's actual state, None when it has no row."""

    current: str | None


def _current(conn: Connection, initiative: str, task: str) -> WorkItemReadRow | None:
    return next((r for r in work_items(conn, initiative) if r["task_id"] == task), None)


def _written(row: WorkItemReadRow) -> WorkItemRecord:
    return cast(
        WorkItemRecord,
        {
            **{k: row[k] for k in ("initiative", "task_id", "phase", "state", "updated_at", "updated_by")},
            "needs": list(row["needs"]),
        },
    )


def _cas(
    conn: Connection, initiative: str, task: str, state: str, by: str, phase: str | None, now: str, expected: str
) -> WorkItemRecord | Mismatch | None:
    """The compare lives in the write's own statement, so two writers cannot both match."""
    mark = conn.dialect.placeholder
    with conn.transaction():
        if expected == ABSENT:
            row = work_item_row(initiative, task, phase or "", state, [], now, by)
            sql = insert_ignore(conn.dialect, "work_items", list(row), ("initiative", "task_id"))
            params = [json_text(v) if k == "needs_json" else v for k, v in row.items()]
            applied = phase is not None and conn.execute(sql, params) == 1
        else:
            sql = (
                f"UPDATE work_items SET state = {mark}, updated_at = {mark}, updated_by = {mark} "
                f"WHERE initiative = {mark} AND task_id = {mark} AND state = {mark}"
            )
            applied = conn.execute(sql, [state, now, by, initiative, task, expected]) == 1
        current = _current(conn, initiative, task)
    if current is None:
        return None if expected == ABSENT else Mismatch(None)
    return _written(current) if applied else Mismatch(current["state"])


def set_state(
    conn: Connection,
    initiative: str,
    task: str,
    state: str,
    by: str,
    phase: str | None,
    now: str,
    *,
    expected: str | None = None,
) -> WorkItemRecord | Mismatch | None:
    """The row as written; with `expected`, only if the state equals it, else Mismatch, and a missing row is Mismatch(None) unless expected is ABSENT.

    Raises ValueError, writing nothing, for a `state` or an `expected` that is not a work state (`core.workstore.STATES`)."""
    unknown = [s for s in (state, expected) if s is not None and s != ABSENT and s not in STATES]
    if unknown:
        raise ValueError(f"unknown work state {unknown[0]!r}; expected one of {', '.join(STATES)}")
    if expected is not None:
        return _cas(conn, initiative, task, state, by, phase, now, expected)
    mark = conn.dialect.placeholder
    with conn.transaction():
        if phase is None:
            sql = (
                f"UPDATE work_items SET state = {mark}, updated_at = {mark}, updated_by = {mark} "
                f"WHERE initiative = {mark} AND task_id = {mark}"
            )
            conn.execute(sql, [state, now, by, initiative, task])
        else:
            row = work_item_row(initiative, task, phase, state, [], now, by)
            cols = ", ".join(row)
            marks = ", ".join(mark for _ in row)
            sql = (
                f"INSERT INTO work_items ({cols}) VALUES ({marks}) "
                f"ON CONFLICT (initiative, task_id) DO UPDATE SET "
                f"state = excluded.state, updated_at = excluded.updated_at, updated_by = excluded.updated_by"
            )
            params = [json_text(v) if k == "needs_json" else v for k, v in row.items()]
            conn.execute(sql, params)
        current = _current(conn, initiative, task)
    return None if current is None else _written(current)
