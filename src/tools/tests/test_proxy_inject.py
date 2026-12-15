from agent_tools.proxy_accounts import Account
from agent_tools.proxy_inject import CLAUDE_UPSTREAM, inject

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


def test_an_oauth_account_sets_a_bearer_the_oauth_beta_and_no_x_api_key():
    _, headers = inject("claude", OAUTH, INCOMING) or ("", {})
    assert headers == {
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
        "anthropic-beta": "oauth-2025-04-20",
        "Authorization": "Bearer fake-oauth-token-b",
    }


def test_an_incoming_beta_is_kept_beside_the_oauth_one_and_never_repeated():
    _, kept = inject("claude", OAUTH, {"Anthropic-Beta": "x"}) or ("", {})
    assert kept == {"anthropic-beta": "x,oauth-2025-04-20", "Authorization": "Bearer fake-oauth-token-b"}
    _, again = inject("claude", OAUTH, {"anthropic-beta": "oauth-2025-04-20"}) or ("", {})
    assert again["anthropic-beta"] == "oauth-2025-04-20"


def test_an_unknown_provider_has_no_entry():
    assert inject("nonesuch", KEY, INCOMING) is None
