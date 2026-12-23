"""Each account's figure and stop on the chair status line and on the worker status account lines, from literal facts."""

from datetime import UTC, datetime

from agent_tools import pacing, pacing_accounts
from agent_tools.chair_report import format_status

NOW = datetime(2026, 12, 23, 18, 5, tzinfo=UTC)  # 13:05 EST
STOPPED = {"key": "claude:work", "unit": "weekly_percent", "figure": 91.0, "stop": 60.0, "stopped": True}
OPEN = {"key": "gemini:main", "unit": "requests_per_window", "figure": 480.0, "stop": 500.0, "stopped": False}
LIMITS = {
    "hard_stop": False,
    "weekly_fraction": 0.61,
    "hard_stop_fraction": 0.9,
    "five_hour_fraction": 0.42,
    "window_start_day": None,
    "window_source": "meter",
    "weekly_source": "meter",
}
FACTS = {
    "limits": LIMITS,
    "dispatch": {"max_in_flight": 4, "live_runs": 2},
    "last_housekeeping_at": None,
}
WEEKLY = "limits 5h 42% (meter) weekly 61%/90% (meter) | holding"


def _line(accounts: list[dict]) -> str:
    return format_status({**FACTS, "limits": {**LIMITS, "accounts": accounts}}, [], [], NOW)


def test_the_chair_line_names_each_account_with_its_figure_and_stop_and_marks_only_the_stopped_one() -> None:
    line = _line([STOPPED, OPEN])
    assert "limits 5h 42% (meter) claude:work 91% of 60% STOPPED, gemini:main 480 of 500 requests | holding" in line


def test_an_unmeasured_account_reads_unmeasured_and_a_token_account_names_its_unit() -> None:
    tokens = {"key": "claude:b", "unit": "tokens_per_window", "figure": None, "stop": 2000.0, "stopped": False}
    assert "(meter) claude:b unmeasured of 2000 tokens, gemini:main 480 of 500 requests |" in _line([tokens, OPEN])


def test_a_single_default_account_or_none_keeps_the_weekly_fragment() -> None:
    default = {**OPEN, "key": "claude:default", "unit": "weekly_percent", "figure": 12.0, "stop": 93.0}
    assert WEEKLY in format_status(FACTS, [], [], NOW)
    assert WEEKLY in _line([default])
    assert WEEKLY in _line([])


def test_the_worker_status_account_lines_show_a_stopped_and_an_open_account() -> None:
    seen = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)
    percent = pacing.AccountStop("weekly_percent", 60.0)
    requests = pacing.AccountStop("requests_per_window", 500.0, 5.0)
    verdicts = {
        "claude:work": pacing.AccountVerdict(True, pacing.AccountFigure("claude:work", "weekly_percent", 91.0, seen), percent, "at"),
        "gemini:main": pacing.AccountVerdict(False, pacing.AccountFigure("gemini:main", "requests_per_window", 480.0, seen), requests, "under"),
    }
    assert pacing_accounts.standing_lines(verdicts) == [
        "account claude:work: figure 91, stop 60 weekly_percent, STOPPED",
        "account gemini:main: figure 480, stop 500 requests_per_window, open",
    ]
