"""A worker claims only while its own account has room, and publishes that account's meter reading to the store."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_tools import pacing, pacing_accounts, run_store, worker_ports

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
ACCOUNT = "claude:work"


def test_the_account_is_the_profile_s_key_and_the_default_when_it_is_absent_or_malformed():
    assert pacing_accounts.own_account(None) == "claude:default"
    assert pacing_accounts.own_account("Not An Account") == "claude:default"
    assert pacing_accounts.own_account(7) == "claude:default"
    assert pacing_accounts.own_account(ACCOUNT) == ACCOUNT


def test_the_status_lines_show_each_account_s_figure_and_stop_sorted_by_key():
    stop = pacing.AccountStop("weekly_percent", 93.0)
    seen = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    verdicts = {
        "claude:b": pacing.AccountVerdict(False, None, stop, "unmeasured"),
        "claude:a": pacing.AccountVerdict(True, pacing.AccountFigure("claude:a", "weekly_percent", 95.0, seen), stop, "at"),
    }
    assert pacing_accounts.standing_lines(verdicts) == [
        "account claude:a: figure 95, stop 93 weekly_percent, STOPPED",
        "account claude:b: figure unmeasured, stop 93 weekly_percent, open",
    ]


def test_a_change_of_the_account_s_answer_is_one_line_and_no_change_is_none():
    stop = worker_ports.account_change("w", ACCOUNT, True, False, "at 90 of 80")
    assert stop == "worker: w stops claiming, its account is at its stop: at 90 of 80"
    assert worker_ports.account_change("w", ACCOUNT, False, True, "under").startswith("worker: w claims again")
    assert worker_ports.account_change("w", ACCOUNT, True, True, "under") is None
    assert worker_ports.account_change("w", ACCOUNT, False, False, "at 90") is None


def _reading(tmp_path: Path, weekly: float, at: datetime = NOW) -> Path:
    path = tmp_path / "rate-limits.json"
    doc = {
        "five_hour": {"used_percentage": 5.0, "resets_at": int((at + timedelta(hours=3)).timestamp())},
        "seven_day": {"used_percentage": weekly, "resets_at": int((at + timedelta(days=3)).timestamp())},
        "observed_at": at.isoformat(),
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _policy(runs_dir: Path, stop: float) -> None:
    runs_dir.mkdir(parents=True, exist_ok=True)
    policy = {"accounts": {ACCOUNT: {"unit": "weekly_percent", "stop": stop}}}
    (runs_dir / "policy.pacing.json").write_text(json.dumps(policy), encoding="utf-8")


def _worker(tmp_path: Path, meter: Path, clock, log: list[str], monotonic=lambda: 0.0):
    return worker_ports.build(
        tmp_path, name="w", declared=[], lanes=1, version="", machine_id="m", account=ACCOUNT, meter_path=meter,
        clock=clock, log=log.append, monotonic=monotonic)


def test_a_worker_publishes_its_account_s_meter_row_and_logs_when_the_account_stops(tmp_path):
    runs_dir = tmp_path / "runs"
    _policy(runs_dir, 80.0)
    log: list[str] = []
    ports, store = _worker(tmp_path, _reading(tmp_path, 95.0), lambda: NOW, log)
    try:
        assert ports.account_open() is False
        assert ports.account_open() is False  # asked again: still closed, said once
    finally:
        store.close()
    published = run_store.newest_meter_per_account(runs_dir)
    assert published[ACCOUNT]["account"] == ACCOUNT
    assert published[ACCOUNT]["seven_day"]["used_percentage"] == 95.0
    stops = [line for line in log if "stops claiming" in line]
    assert len(stops) == 1 and "claude:work" in stops[0]


def test_a_worker_whose_account_has_room_again_claims_and_says_so(tmp_path):
    runs_dir = tmp_path / "runs"
    _policy(runs_dir, 80.0)
    log: list[str] = []
    now, seconds = [NOW], [0.0]
    ports, store = _worker(tmp_path, _reading(tmp_path, 95.0), lambda: now[0], log, lambda: seconds[0])
    try:
        assert ports.account_open() is False
        now[0], seconds[0] = NOW + timedelta(minutes=2), 120.0  # past the one-a-minute publish
        _reading(tmp_path, 10.0, now[0])
        assert ports.account_open() is True
    finally:
        store.close()
    assert len([line for line in log if "claims again" in line]) == 1
    assert len([line for line in log if "stops claiming" in line]) == 1


def test_a_meter_read_twice_in_a_minute_is_published_once(tmp_path):
    runs_dir = tmp_path / "runs"
    _policy(runs_dir, 80.0)
    ports, store = _worker(tmp_path, _reading(tmp_path, 40.0), lambda: NOW, [])
    try:
        ports.account_open()
        _reading(tmp_path, 41.0)
        ports.account_open()
    finally:
        store.close()
    assert run_store.newest_meter_per_account(runs_dir)[ACCOUNT]["seven_day"]["used_percentage"] == 40.0


def test_a_missing_meter_file_publishes_nothing_and_leaves_the_account_open(tmp_path):
    log: list[str] = []
    ports, store = _worker(tmp_path, tmp_path / "absent.json", lambda: NOW, log)
    try:
        assert ports.account_open() is True
    finally:
        store.close()
    assert run_store.newest_meter_per_account(tmp_path / "runs") == {} and log == []
