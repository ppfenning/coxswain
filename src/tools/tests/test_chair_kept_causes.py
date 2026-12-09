"""The bounded actions window: an old needs_chair row is kept only for a cause some reader reads at any age.

Each case runs the window's own SQL (`actions_query`, and `window_tail_query` through `count_and_tail_on`) on a SQLite
store holding literal rows, and checks the two statements return the same rows."""

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from agent_tools.chair_read_stale import _KEPT_KINDS, actions_cutoff, actions_query, count_and_tail_on

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
OLD = "2026-10-01T08:00:00Z"
RECENT = "2026-12-08T08:00:00Z"


def need(ts: str, cause: str) -> dict[str, object]:
    return {"ts": ts, "kind": "needs_chair", "action_json": {"kind": "needs_chair", "cause": cause}}


def store(rows: list[dict[str, object]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE chair_actions (ts TEXT, epoch INTEGER, holder TEXT, kind TEXT, target TEXT, status TEXT, "
                 "reason TEXT, action_json TEXT, PRIMARY KEY (ts, holder, kind, target))")
    for n, r in enumerate(rows):
        conn.execute("INSERT INTO chair_actions VALUES (?, 1, 'chair', ?, ?, 'done', '', ?)",
                     (r["ts"], r["kind"], f"t{n}", json.dumps(r["action_json"])))
    return conn


def window_rows(rows: list[dict[str, object]]) -> list[tuple[str, str]]:
    """The (ts, kind) of each row the window's SELECT returns, after checking the count-and-tail statement agrees."""
    conn = store(rows)
    sql, params = actions_query("?", NOW)
    read = sorted((r["ts"], r["kind"]) for r in conn.execute(sql, params).fetchall())
    count, tail = count_and_tail_on(conn, "?", actions_cutoff(NOW, 7), "")
    assert count == len(read) and sorted((r["ts"], r["kind"]) for r in tail) == read
    return read


@pytest.mark.parametrize("cause", ["idle_stall", "deferred_land_deadlock", "idle_ready", "decompose_stalled",
                                   "decompose_missing_idea", "decompose_queued_after_rows", "stale_checkout",
                                   "held_file", "relaunch_loop", "no_run"])
def test_an_old_need_of_a_kept_cause_stays(cause):
    row = need(OLD, cause)
    assert window_rows([row]) == [(OLD, "needs_chair")]


def test_an_old_need_of_another_cause_falls_out():
    row = need(OLD, "steer_deferred")
    assert window_rows([row]) == []


def test_a_recent_need_of_another_cause_stays():
    row = need(RECENT, "steer_deferred")
    assert window_rows([row]) == [(RECENT, "needs_chair")]


def test_an_old_need_with_no_cause_falls_out():
    assert window_rows([{"ts": OLD, "kind": "needs_chair", "action_json": {"kind": "needs_chair"}}]) == []


@pytest.mark.parametrize("kind", _KEPT_KINDS)
def test_every_other_kept_kind_stays_at_any_age(kind):
    assert window_rows([{"ts": OLD, "kind": kind, "action_json": {"kind": kind}}]) == [(OLD, kind)]


def test_a_mixed_store_keeps_recent_needs_and_old_kept_causes_only():
    rows = [need(RECENT, "steer_deferred"), need(OLD, "no_run"), need(OLD, "steer_deferred"), need(OLD, "login_lapsed")]
    assert window_rows(rows) == [(OLD, "needs_chair"), (RECENT, "needs_chair")]


def test_an_old_status_row_naming_a_kept_cause_falls_out():
    assert window_rows([{"ts": OLD, "kind": "status", "action_json": {"kind": "status", "cause": "no_run"}}]) == []


def test_an_old_row_of_an_unkept_kind_falls_out():
    assert window_rows([{"ts": OLD, "kind": "status", "action_json": {"kind": "status"}}]) == []
