from agent_tools.proxy_accounts import Account
from agent_tools.proxy_inject import inject
from agent_tools.proxy_inject_gemini import (
    GEMINI_API_UPSTREAM,
    GEMINI_CODE_ASSIST_UPSTREAM,
    accounts_for_path,
    inject_gemini,
)

KEY = Account(id="gemini-a", provider="gemini", kind="api_key", secret="fake-gemini-key-a")
OAUTH = Account(id="gemini-b", provider="gemini", kind="oauth", secret="fake-gemini-oauth-b")
INCOMING = {
    "Authorization": "Bearer fake-host-token",
    "X-Goog-Api-Key": "fake-lane-key",
    "x-api-key": "fake-lane-other-key",
    "Host": "proxy.invalid",
    "content-type": "application/json",
}


def test_an_oauth_account_sets_a_bearer_on_the_code_assist_upstream_and_drops_the_incoming_credentials():
    base, headers = inject_gemini(OAUTH, INCOMING)
    assert base == GEMINI_CODE_ASSIST_UPSTREAM
    assert headers == {"content-type": "application/json", "Authorization": "Bearer fake-gemini-oauth-b"}


def test_an_api_key_account_sets_the_api_key_header_on_the_api_upstream_and_drops_the_incoming_credentials():
    base, headers = inject_gemini(KEY, INCOMING)
    assert base == GEMINI_API_UPSTREAM
    assert headers == {"content-type": "application/json", "x-goog-api-key": "fake-gemini-key-a"}


def test_the_provider_table_reaches_the_gemini_adapter():
    assert inject("gemini", OAUTH, INCOMING) == inject_gemini(OAUTH, INCOMING)


def test_a_code_assist_path_keeps_only_oauth_accounts():
    assert accounts_for_path((KEY, OAUTH), "/v1internal:streamGenerateContent?alt=sse") == (OAUTH,)


def test_an_api_path_keeps_only_api_key_accounts():
    assert accounts_for_path((KEY, OAUTH), "/v1beta/models/m:streamGenerateContent?alt=sse") == (KEY,)


def test_a_code_assist_path_with_only_an_api_key_account_keeps_none():
    assert accounts_for_path((KEY,), "/v1internal:generateContent") == ()
