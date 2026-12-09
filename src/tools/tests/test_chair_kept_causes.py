"""The bounded actions window: an old needs_chair row is kept only for a cause some reader reads at any age.

Each case runs the window's own SQL (`actions_query`, and `window_tail_query` through `count_and_tail_on`) on a SQLite
store holding literal rows, and checks the two statements return the same rows."""

from datetime import UTC, datetime

import pytest

from agent_tools.chair_read_stale import _KEPT_KINDS, actions_cutoff, actions_query, count_and_tail_on
from tests.test_chair_actions_cache import _sqlite_store, row

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
OLD = "2026-10-01T08:00:00Z"
RECENT = "2026-12-08T08:00:00Z"


def window_rows(rows: list[dict[str, object]]) -> list[tuple[str, str]]:
    """The (ts, kind) of each row the window's SELECT returns, after checking the count-and-tail statement agrees."""
    conn = _sqlite_store(rows)
    sql, params = actions_query("?", NOW)
    read = sorted((r["ts"], r["kind"]) for r in conn.execute(sql, params).fetchall())
    count, tail = count_and_tail_on(conn, "?", actions_cutoff(NOW, 7), "")
    assert count == len(read) and sorted((r["ts"], r["kind"]) for r in tail) == read
    return read


@pytest.mark.parametrize("cause", ["idle_stall", "deferred_land_deadlock", "idle_ready", "decompose_stalled",
                                   "decompose_missing_idea", "decompose_queued_after_rows", "stale_checkout",
                                   "held_file", "relaunch_loop", "no_run"])
def test_an_old_need_of_a_kept_cause_stays(cause):
    assert window_rows([row(OLD, "needs_chair", "t0", cause=cause)]) == [(OLD, "needs_chair")]


def test_an_old_need_of_another_cause_falls_out():
    assert window_rows([row(OLD, "needs_chair", "t0", cause="steer_deferred")]) == []


def test_a_recent_need_of_another_cause_stays():
    assert window_rows([row(RECENT, "needs_chair", "t0", cause="steer_deferred")]) == [(RECENT, "needs_chair")]


def test_an_old_need_with_no_cause_falls_out():
    assert window_rows([row(OLD, "needs_chair", "t0")]) == []


@pytest.mark.parametrize("kind", _KEPT_KINDS)
def test_every_other_kept_kind_stays_at_any_age(kind):
    assert window_rows([row(OLD, kind, "t0")]) == [(OLD, kind)]


def test_a_mixed_store_keeps_recent_needs_and_old_kept_causes_only():
    rows = [row(RECENT, "needs_chair", "t0", cause="steer_deferred"), row(OLD, "needs_chair", "t1", cause="no_run"),
            row(OLD, "needs_chair", "t2", cause="steer_deferred"), row(OLD, "needs_chair", "t3", cause="login_lapsed")]
    assert window_rows(rows) == [(OLD, "needs_chair"), (RECENT, "needs_chair")]
