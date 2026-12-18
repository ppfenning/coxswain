"""Unit tests for `harness.alarm_standing`."""

from __future__ import annotations

import json

from harness.alarm_standing import standing_alarm, touched_action_json


def _needs_row(ts: str, target: str = "t1", cause: str = "review", reason: str = "needs review") -> dict[str, object]:
    return {
        "ts": ts,
        "holder": "chair-a",
        "kind": "needs_chair",
        "target": target,
        "status": "recorded",
        "reason": reason,
        "action_json": json.dumps({"ts": ts, "kind": "needs_chair", "cause": cause, "reason": reason, "task_id": target}),
    }


def _action(ts: str = "2026-12-10T00:05:00Z", cause: str = "review", reason: str = "needs review") -> dict[str, object]:
    return {"ts": ts, "epoch": 2, "kind": "needs_chair", "status": "recorded", "cause": cause, "reason": reason, "task_id": "t1"}


def test_identical_standing_alarm_matches_newest_open_row():
    oldest = _needs_row("2026-12-10T00:01:00Z")
    assert standing_alarm(_action(), [oldest]) == oldest


def test_changed_reason_returns_none():
    oldest = _needs_row("2026-12-10T00:01:00Z", reason="old reason")
    assert standing_alarm(_action(reason="new reason"), [oldest]) is None


def test_changed_cause_returns_none():
    oldest = _needs_row("2026-12-10T00:01:00Z", cause="review")
    assert standing_alarm(_action(cause="held_file"), [oldest]) is None


def test_no_run_cause_is_never_deduped():
    oldest = _needs_row("2026-12-10T00:01:00Z", cause="no_run", reason="no run")
    assert standing_alarm(_action(cause="no_run", reason="no run"), [oldest]) is None


def test_non_needs_chair_action_returns_none():
    oldest = _needs_row("2026-12-10T00:01:00Z")
    assert standing_alarm({"ts": "2026-12-10T00:05:00Z", "kind": "land", "status": "landed", "task_id": "t1"}, [oldest]) is None


def test_closed_by_landed_land_or_land_phase_returns_none():
    for close_kind in ("land", "land_phase"):
        rows = [
            _needs_row("2026-12-10T00:01:00Z"),
            {"ts": "2026-12-10T00:02:00Z", "kind": close_kind, "target": "t1", "status": "landed", "reason": ""},
        ]
        assert standing_alarm(_action(), rows) is None


def test_closed_by_relaunch_done_returns_none():
    rows = [
        _needs_row("2026-12-10T00:01:00Z"),
        {"ts": "2026-12-10T00:02:00Z", "kind": "relaunch", "target": "t1", "status": "done", "reason": ""},
    ]
    assert standing_alarm(_action(), rows) is None


def test_closed_by_check_login_ok_top_level_and_nested():
    for reason in ('{"login_ok": true}', '{"versions": {"login_ok": true}}'):
        rows = [
            _needs_row("2026-12-10T00:01:00Z"),
            {"ts": "2026-12-10T00:02:00Z", "kind": "check_login", "target": "", "status": "recorded", "reason": reason},
        ]
        assert standing_alarm(_action(), rows) is None


def test_check_login_false_does_not_close_standing_alarm():
    standing = _needs_row("2026-12-10T00:01:00Z")
    rows = [
        standing,
        {"ts": "2026-12-10T00:02:00Z", "kind": "check_login", "target": "", "status": "recorded", "reason": '{"login_ok": false}'},
    ]
    assert standing_alarm(_action(), rows) == standing


def test_older_matching_row_hidden_behind_newer_different_needs_chair_returns_none():
    rows = [
        _needs_row("2026-12-10T00:01:00Z", reason="first"),
        _needs_row("2026-12-10T00:02:00Z", reason="second"),
    ]
    assert standing_alarm(_action(reason="first"), rows) is None


def test_empty_target_rows_returns_none():
    assert standing_alarm(_action(), []) is None


def test_touched_action_json_sets_last_seen_and_preserves_existing_fields():
    raw = json.dumps({"ts": "2026-12-10T00:01:00Z", "kind": "needs_chair", "cause": "review", "task_id": "t1"})
    updated = json.loads(touched_action_json(raw, "2026-12-10T00:09:00Z"))
    assert updated == {
        "ts": "2026-12-10T00:01:00Z",
        "kind": "needs_chair",
        "cause": "review",
        "task_id": "t1",
        "last_seen": "2026-12-10T00:09:00Z",
    }
