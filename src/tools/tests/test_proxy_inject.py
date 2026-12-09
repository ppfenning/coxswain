from agent_tools.proxy_accounts import Account
from agent_tools.proxy_inject import CLAUDE_UPSTREAM, INJECTORS, inject

KEY = Account(id="claude-a", provider="claude", kind="api_key", secret="sk-fake-key-a")
OAUTH = Account(id="claude-b", provider="claude", kind="oauth", secret="fake-oauth-token-b")
INCOMING = {
    "Authorization": "Bearer fake-host-token",
    "X-Api-Key": "fake-lane-key",
    "Host": "proxy.invalid",
    "anthropic-version": "2023-06-01",
    "content-type": "application/json",
}


def test_an_api_key_account_sets_x_api_key_and_drops_the_incoming_credentials():
    base, headers = inject("claude", KEY, INCOMING) or ("", {})
    assert base == CLAUDE_UPSTREAM
    assert headers == {"anthropic-version": "2023-06-01", "content-type": "application/json", "x-api-key": "sk-fake-key-a"}


def test_an_oauth_account_sets_a_bearer_and_no_x_api_key():
    _, headers = inject("claude", OAUTH, INCOMING) or ("", {})
    assert headers == {
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
        "Authorization": "Bearer fake-oauth-token-b",
    }


def test_incoming_credential_headers_are_dropped_whatever_their_case():
    _, headers = inject("claude", KEY, {"AUTHORIZATION": "Bearer x", "x-API-key": "y"}) or ("", {})
    assert headers == {"x-api-key": "sk-fake-key-a"}


def test_an_unknown_provider_has_no_entry():
    assert inject("gemini", KEY, INCOMING) is None


def test_the_table_holds_only_claude():
    assert set(INJECTORS) == {"claude"}
