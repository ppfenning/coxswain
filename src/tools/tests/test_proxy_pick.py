import json
from dataclasses import replace
from datetime import UTC, datetime

from agent_tools.proxy_accounts import Account, parse_accounts
from agent_tools.proxy_pick import pick_account, since_text, window_bounds
from agent_tools.usage_window import DEFAULT_POLICY
from harness.cause_rule import classify_cause

START = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)


def _account(name: str, ceiling: float | None = 10.0) -> Account:
    return Account(name, "claude", "api_key", "sk-x", ceiling_usd=ceiling, window_start=START, window_hours=5.0)


def test_an_entry_may_carry_a_ceiling_and_its_window():
    text = json.dumps({"accounts": [
        {"id": "a", "provider": "claude", "kind": "api_key", "api_key": "k", "ceiling_usd": 12.5,
         "window_start": "2026-12-10T00:00:00Z", "window_hours": 5},
        {"id": "b", "provider": "claude", "kind": "api_key", "api_key": "k", "ceiling_usd": "x", "window_start": "soon"},
    ]})
    (a, b), problem = parse_accounts(text)
    assert problem is None
    assert (a.ceiling_usd, a.window_start, a.window_hours) == (12.5, START, 5.0)
    assert (b.ceiling_usd, b.window_start, b.window_hours) == (None, None, None)


def test_a_window_repeats_and_is_read_as_text_in_utc():
    account = _account("a")
    assert window_bounds(account, datetime(2026, 12, 10, 11, 0, tzinfo=UTC)) == (
        datetime(2026, 12, 10, 10, 0, tzinfo=UTC), datetime(2026, 12, 10, 15, 0, tzinfo=UTC))
    assert window_bounds(_account("a", None), NOW) is None
    assert since_text(START) == "2026-12-10T00:00:00Z"


def test_the_account_with_the_most_headroom_is_picked():
    picked, reason = pick_account((_account("a"), _account("b")), {"a": 5.0, "b": 1.0}, DEFAULT_POLICY, NOW)
    assert picked is not None and picked.id == "b" and reason == ""


def test_an_account_at_its_stop_is_passed_over_and_with_no_other_it_is_refused():
    picked, _ = pick_account((_account("a"), _account("b")), {"a": 9.95, "b": 4.0}, DEFAULT_POLICY, NOW)
    assert picked is not None and picked.id == "b"
    picked, reason = pick_account((_account("a"),), {"a": 10.0}, DEFAULT_POLICY, NOW)
    assert picked is None and "usage limit" in reason


def test_with_every_account_at_its_stop_none_is_picked_and_the_reason_names_each():
    picked, reason = pick_account((_account("a"), _account("b")), {"a": 10.0, "b": 9.99}, DEFAULT_POLICY, NOW)
    assert picked is None
    assert reason.startswith("usage limit reached for account a (") and "; b (" in reason


def test_an_account_without_a_ceiling_never_stops_and_ranks_last():
    picked, _ = pick_account((_account("free", None), _account("paced")), {"paced": 1.0}, DEFAULT_POLICY, NOW)
    assert picked is not None and picked.id == "paced"
    only, _ = pick_account((_account("free", None),), {"free": 1000.0}, DEFAULT_POLICY, NOW)
    assert only is not None and only.id == "free"


def test_the_refusal_is_a_429_the_cause_rule_classifies_as_a_limit_stop():
    accounts = (_account("a"), _account("b"))
    _, reason = pick_account(accounts, {"a": 10.0, "b": 10.0}, DEFAULT_POLICY, NOW)
    assert classify_cause("refused", reason) == "harness"


def test_a_paced_account_whose_spend_is_unreadable_or_whose_limit_is_malformed_is_refused():
    picked, reason = pick_account((_account("a"),), {"a": None}, DEFAULT_POLICY, NOW)
    assert picked is None
    assert reason == "usage limit reached for account a (usage not readable; refused until the store answers)"
    broken = replace(_account("b"), pacing_problem="ceiling_usd not readable")
    picked, reason = pick_account((broken,), {"b": 0.0}, DEFAULT_POLICY, NOW)
    assert picked is None and reason == "usage limit reached for account b (ceiling_usd not readable)"
    unpaced = _account("c", None)
    assert pick_account((unpaced,), {"c": None}, DEFAULT_POLICY, NOW)[0] == unpaced
