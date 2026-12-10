from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from test_run_store import chair_actions_table

from agent_tools import account_standing, cli, pacing, usage_window

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
WEEKLY_93 = pacing.AccountStop("weekly_percent", 93.0)
REQUESTS_500 = pacing.AccountStop("requests_per_window", 500.0, 5.0)


def _figure(unit: pacing.AccountUnit, used: float, age: timedelta = timedelta(minutes=1)) -> pacing.AccountFigure:
    return pacing.AccountFigure("claude:a", unit, used, NOW - age)


def test_94_percent_against_a_93_percent_stop_is_stopped() -> None:
    verdict = pacing.judge_account(_figure("weekly_percent", 94.0), WEEKLY_93, NOW)
    assert verdict.stopped
    assert verdict.reason == "claude:a: weekly_percent 94 of stop 93; stopped"


def test_80_percent_against_a_93_percent_stop_is_not_stopped() -> None:
    assert not pacing.judge_account(_figure("weekly_percent", 80.0), WEEKLY_93, NOW).stopped


def test_500_requests_against_a_500_request_stop_is_stopped() -> None:
    assert pacing.judge_account(_figure("requests_per_window", 500.0), REQUESTS_500, NOW).stopped


def test_a_unit_mismatch_is_not_stopped_and_says_so() -> None:
    verdict = pacing.judge_account(_figure("tokens_per_window", 9e9), WEEKLY_93, NOW)
    assert not verdict.stopped
    assert "tokens_per_window but stop is weekly_percent; not judged" in verdict.reason


def test_a_figure_older_than_the_bound_is_not_stopped_and_says_so() -> None:
    verdict = pacing.judge_account(_figure("weekly_percent", 99.0, timedelta(hours=2)), WEEKLY_93, NOW)
    assert not verdict.stopped
    assert "stale" in verdict.reason


def test_an_account_with_no_entry_falls_back_to_the_weekly_hard_stop_fraction() -> None:
    assert pacing.stop_for(usage_window.DEFAULT_POLICY, "claude:z") == pacing.AccountStop("weekly_percent", 93.0)


def test_an_account_with_an_entry_keeps_its_own_stop() -> None:
    policy = pacing.Policy((), ("deep",), ("high",), 0.0, accounts={"claude:a": REQUESTS_500})
    assert pacing.stop_for(policy, "claude:a") == REQUESTS_500


def test_a_policy_file_naming_two_accounts_resolves_to_two_stops(tmp_path: Path) -> None:
    doc = {"accounts": {
        "claude:a": {"unit": "weekly_percent", "stop": 60},
        "codex:b": {"unit": "requests_per_window", "stop": 500, "window_hours": 5},
    }}
    (tmp_path / "policy.pacing.json").write_text(json.dumps(doc))
    assert cli._resolved_pacing_policy(tmp_path).accounts == {
        "claude:a": pacing.AccountStop("weekly_percent", 60.0),
        "codex:b": pacing.AccountStop("requests_per_window", 500.0, 5.0),
    }


def test_a_malformed_entry_is_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    doc = {"accounts": {
        "Claude A": {"unit": "weekly_percent", "stop": 60},
        "claude:b": {"unit": "weekly_percent", "stop": "high"},
        "claude:c": {"unit": "requests_per_window", "stop": 500},
        "claude:d": {"unit": "miles", "stop": 5},
        "claude:e": {"unit": "weekly_percent", "stop": 70},
    }}
    (tmp_path / "policy.pacing.json").write_text(json.dumps(doc))
    assert cli._resolved_pacing_policy(tmp_path).accounts == {"claude:e": pacing.AccountStop("weekly_percent", 70.0)}


def _meter_doc(account: str, weekly_pct: float, age: timedelta) -> dict:
    observed = datetime.now(UTC) - age
    weekly = {"used_percentage": weekly_pct, "resets_at": int((observed + timedelta(days=3)).timestamp())}
    return {"account": account, "five_hour": None, "seven_day": weekly, "observed_at": observed.isoformat()}


def _store(runs_dir: Path, *docs: dict) -> None:
    chair_actions_table(runs_dir, *({"kind": "meter", "ts": d["observed_at"], "action_json": json.dumps(d)} for d in docs))


def test_standing_judges_the_accounts_own_row_against_its_own_stop(tmp_path: Path) -> None:
    _store(tmp_path, _meter_doc("claude:a", 50.0, timedelta(minutes=1)), _meter_doc("claude:b", 94.0, timedelta(minutes=1)))
    policy = pacing.Policy((), ("deep",), ("high",), 0.0)
    now = datetime.now(UTC)
    assert not account_standing.standing(tmp_path, "claude:a", policy, now).stopped
    assert account_standing.standing(tmp_path, "claude:b", policy, now).stopped


def test_standing_of_an_account_with_no_row_is_not_stopped_and_unmeasured(tmp_path: Path) -> None:
    _store(tmp_path, _meter_doc("claude:a", 50.0, timedelta(minutes=1)))
    verdict = account_standing.standing(tmp_path, "claude:q", usage_window.DEFAULT_POLICY, datetime.now(UTC))
    assert not verdict.stopped and "unmeasured" in verdict.reason
