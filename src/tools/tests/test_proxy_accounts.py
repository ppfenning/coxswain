import os

from agent_tools.proxy_accounts import Account, accounts_for, check_mode, load_accounts, parse_accounts

TEXT = (
    '{"accounts": [{"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-key-a"},'
    ' {"id": "claude-b", "provider": "claude", "kind": "oauth", "access_token": "fake-oauth-token-b"}]}'
)


def test_owner_only_mode_is_accepted():
    assert check_mode("accounts.json", 0o100600) is None


def test_a_mode_granting_group_or_other_is_refused_naming_path_and_mode():
    for mode, shown in ((0o644, "0644"), (0o640, "0640"), (0o604, "0604"), (0o666, "0666")):
        refusal = check_mode("/tmp/accounts.json", mode) or ""
        assert "/tmp/accounts.json" in refusal and shown in refusal


def test_two_accounts_parse_in_file_order():
    accounts, problem = parse_accounts(TEXT)
    assert problem is None
    assert accounts == (
        Account(id="claude-a", provider="claude", kind="api_key", secret="sk-fake-key-a"),
        Account(id="claude-b", provider="claude", kind="oauth", secret="fake-oauth-token-b"),
    )
    assert accounts_for(accounts, "claude")[0].id == "claude-a"
    assert accounts_for(accounts, "gemini") == ()


def test_an_unknown_kind_a_missing_secret_and_bad_json_are_problems():
    unknown = '{"accounts": [{"id": "a", "provider": "claude", "kind": "cookie", "api_key": "s"}]}'
    missing = '{"accounts": [{"id": "a", "provider": "claude", "kind": "oauth", "api_key": "s"}]}'
    assert "cookie" in (parse_accounts(unknown)[1] or "")
    assert "access_token" in (parse_accounts(missing)[1] or "")
    assert parse_accounts("not json")[1] is not None
    assert parse_accounts("[]")[1] is not None


def test_load_reads_a_0600_file_and_refuses_a_0644_one(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(TEXT, encoding="utf-8")
    os.chmod(path, 0o600)
    assert load_accounts(path)[1] is None and len(load_accounts(path)[0]) == 2
    os.chmod(path, 0o644)
    accounts, problem = load_accounts(path)
    assert accounts == () and str(path) in (problem or "") and "0644" in (problem or "")


def test_a_missing_file_is_a_problem_naming_the_path(tmp_path):
    assert str(tmp_path / "none.json") in (load_accounts(tmp_path / "none.json")[1] or "")
