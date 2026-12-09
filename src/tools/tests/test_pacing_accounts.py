import pytest

from agent_tools import route_profile
from agent_tools.lane_hosts import LaneHost
from agent_tools.pacing_accounts import (
    DEFAULT_ACCOUNT,
    AccountRefusal,
    accounts_by_host,
    host_account,
    parse_account_key,
)


def test_a_provider_colon_label_key_parses_to_itself():
    assert parse_account_key("claude:work") == "claude:work"


@pytest.mark.parametrize("bad", ["claude:my work", ":work", "work", "claude:", "claude:Work", "claude:me@example.test", "claude:a:b", ""])
def test_a_malformed_key_is_refused_with_a_reason(bad):
    refusal = parse_account_key(bad)
    assert isinstance(refusal, AccountRefusal) and refusal.reason


def test_a_non_text_key_is_refused():
    assert isinstance(parse_account_key(None), AccountRefusal)


def test_a_remote_host_the_profile_does_not_name_has_no_account():
    assert host_account("host-a", (), "host-b", None) is None


def test_the_local_host_with_no_account_anywhere_resolves_to_the_default():
    assert host_account("host-b", (), "host-b", None) == DEFAULT_ACCOUNT == "claude:default"


def test_accounts_by_host_keeps_each_name_with_its_own_answer():
    profile = [LaneHost("host-a", "x", "/w", "claude:work")]
    assert accounts_by_host(["host-a", "host-c", "host-b"], profile, "host-b", None) == {
        "host-a": "claude:work", "host-c": None, "host-b": DEFAULT_ACCOUNT,
    }


def test_a_profile_host_naming_an_account_resolves_to_it():
    assert host_account("host-a", [LaneHost("host-a", "x", "/w", "claude:work")], "host-b", None) == "claude:work"


def test_the_local_host_takes_the_profiles_own_account():
    assert host_account("host-b", [LaneHost("host-b", "x", "/w", "claude:old")], "host-b", "claude:work") == "claude:work"


def test_the_local_account_does_not_apply_to_another_host():
    assert host_account("host-a", (), "host-b", "claude:work") is None


def test_a_malformed_key_carries_the_provider_label_reason():
    refusal = parse_account_key("bad key")
    assert isinstance(refusal, AccountRefusal) and "must be provider:label" in refusal.reason


def test_a_top_level_account_key_is_known_and_read_whole():
    text = "team: t\naccount: claude:work\n"
    assert route_profile.unknown_keys(text) == []
    assert route_profile.parse_profile(text)["account"] == "claude:work"
