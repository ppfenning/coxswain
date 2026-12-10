from agent_tools.host_cmd import proxy_login_status, with_proxy
from agent_tools.proxy_accounts import Account
from agent_tools.proxy_probe import proxy_record
from agent_tools.proxy_server import Refusal, health_reply
from agent_tools.proxy_tokens import issue

BODY = {"accounts": [
    {"id": "claude-a", "login_valid": True, "reason": None},
    {"id": "claude-b", "login_valid": False, "reason": "refresh token revoked"},
]}


def test_a_connection_failure_is_unreachable_and_not_enrolled():
    assert proxy_record(None, None, "connection refused") == {
        "reachable": False, "enrolled": False, "accounts": [], "error": "connection refused",
    }


def test_a_401_or_403_is_reachable_and_not_enrolled():
    for status in (401, 403):
        record = proxy_record(status, None)
        assert (record["reachable"], record["enrolled"], record["accounts"]) == (True, False, [])


def test_a_200_is_reachable_and_enrolled_with_each_accounts_validity():
    assert proxy_record(200, BODY) == {
        "reachable": True, "enrolled": True, "error": None, "accounts": [
            {"id": "claude-a", "login_valid": True, "reason": None},
            {"id": "claude-b", "login_valid": False, "reason": "refresh token revoked"},
        ],
    }


def test_a_200_with_no_readable_body_has_no_accounts():
    assert proxy_record(200, None)["accounts"] == []


def test_the_login_status_names_the_reason_the_host_stops_claiming():
    assert proxy_login_status(proxy_record(None, None, "refused")) == (False, "proxy unreachable")
    assert proxy_login_status(proxy_record(403, None)) == (False, "proxy not enrolled")
    assert proxy_login_status(proxy_record(200, BODY)) == (True, "")


def test_a_failing_record_sets_login_ok_false_with_its_reason_and_a_live_one_leaves_login_alone():
    versions = {"cox": "1", "login_ok": True}
    down = with_proxy(versions, proxy_record(None, None, "refused"))
    assert (down["login_ok"], down["reason"], down["proxy"]["reachable"]) == (False, "proxy unreachable", False)
    live = with_proxy(versions, proxy_record(200, BODY))
    assert live["login_ok"] is True and "reason" not in live and live["proxy"]["enrolled"] is True
    assert with_proxy(versions, None) == versions


def test_the_health_reply_needs_a_listed_hosts_token_and_names_each_accounts_validity():
    accounts = (Account(id="claude-a", provider="claude", kind="api_key", secret="sk-fake-a"),
                Account(id="claude-b", provider="claude", kind="oauth", secret="fake-b"))
    entries = issue((), "host-a", "fake-token-a")
    rows = [{"name": "host-a"}]
    reason = {"claude-b": "revoked"}.get
    assert health_reply({"Authorization": "Bearer fake-token-a"}, entries, accounts, rows, reason) == {"accounts": [
        {"id": "claude-a", "login_valid": True, "reason": None},
        {"id": "claude-b", "login_valid": False, "reason": "revoked"},
    ]}
    assert health_reply({}, entries, accounts, rows, reason) == Refusal(401, "unknown or revoked host token")
    assert health_reply({"Authorization": "Bearer fake-token-a"}, entries, accounts, [], reason).status == 403
