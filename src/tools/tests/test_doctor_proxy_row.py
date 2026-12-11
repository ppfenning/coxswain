import json

from agent_tools import doctor, host_cmd

_GOOD = {
    "reachable": True,
    "enrolled": True,
    "accounts": [
        {"id": "acct-a", "login_valid": True, "reason": None},
        {"id": "acct-b", "login_valid": True, "reason": None},
    ],
    "error": None,
}


def _row(record):
    return doctor._proxy_row({"proxy": record})


def test_a_reachable_enrolled_proxy_with_valid_accounts_passes():
    assert _row(_GOOD) == {"check": "proxy", "ok": True, "detail": "reachable, enrolled, 2 accounts valid"}


def test_an_unreachable_proxy_fails_with_its_error():
    row = _row({**_GOOD, "reachable": False, "enrolled": False, "accounts": [], "error": "connection refused"})
    assert row == {"check": "proxy", "ok": False, "detail": "proxy unreachable: connection refused"}


def test_an_unreachable_proxy_without_an_error_still_fails():
    assert _row({**_GOOD, "reachable": False, "error": None})["detail"] == "proxy unreachable"


def test_a_host_the_proxy_does_not_enroll_fails():
    row = _row({**_GOOD, "enrolled": False, "accounts": []})
    assert row == {"check": "proxy", "ok": False, "detail": "host not enrolled with the proxy"}


def test_an_invalid_account_fails_naming_its_id_and_reason():
    accounts = [*_GOOD["accounts"], {"id": "acct-c", "login_valid": False, "reason": "token expired"}]
    row = _row({**_GOOD, "accounts": accounts})
    assert row == {"check": "proxy", "ok": False, "detail": "invalid login: acct-c: token expired"}


def test_every_invalid_account_is_listed_and_a_missing_reason_is_said():
    accounts = [{"id": "acct-a", "login_valid": False, "reason": "revoked"}, {"id": "acct-b", "login_valid": False, "reason": None}]
    row = _row({**_GOOD, "accounts": accounts})
    assert row["detail"] == "invalid login: acct-a: revoked; acct-b: no reason given"


def test_no_proxy_fact_skips_the_row_and_passes():
    assert doctor._proxy_row({}) == {"check": "proxy", "ok": True, "detail": "skipped: no proxy configured"}


def test_checks_lists_the_proxy_row_after_the_claude_token_row():
    names = [r["check"] for r in doctor.checks({"proxy": _GOOD})]
    assert names[names.index("claude token") + 1] == "proxy"


def test_a_failing_proxy_row_makes_the_doctor_exit_nonzero():
    assert doctor.exit_code([_row({**_GOOD, "enrolled": False})]) == 1


def test_proxy_of_reads_the_record_a_beat_stored_in_a_hosts_row():
    row = {"name": "host-a", "versions_json": json.dumps({"proxy": _GOOD})}
    assert host_cmd.proxy_of(row) == _GOOD


def test_proxy_of_is_none_without_a_row_or_a_stored_record():
    assert host_cmd.proxy_of(None) is None
    assert host_cmd.proxy_of({"name": "host-a", "versions_json": "{}"}) is None


def test_this_host_row_matches_a_domain_qualified_name():
    rows = [{"name": "host-a.example"}, {"name": "host-b"}]
    assert doctor.this_host_row(rows, "host-a") == rows[0]
    assert doctor.this_host_row(rows, "host-c") is None
