"""The Gemini entry of the proxy's provider table: re-credential a forwarded request with the account's own login.

A lane points CODE_ASSIST_ENDPOINT (subscription login) or GOOGLE_GEMINI_BASE_URL (API key) at the proxy plus `/gemini`.
Unverified: which variable each login honours, and the two upstream hostnames below. To check on a real lane host, run
`gemini --version`, point each variable at a logging endpoint, and note the path prefix and credential header each login
sends. The path picks the account kind (`accounts_for_path`), so a mismatch is refused rather than forwarded.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_tools.proxy_accounts import Account

GEMINI_CODE_ASSIST_UPSTREAM = "https://cloudcode-pa.googleapis.com"
GEMINI_API_UPSTREAM = "https://generativelanguage.googleapis.com"
CODE_ASSIST_PATH_PREFIX = "/v1internal"

# The host's own token, the lane's own login in either header form, and Host, which names the proxy.
_DROPPED = frozenset({"authorization", "x-goog-api-key", "x-api-key", "host"})


def accounts_for_path(accounts: Sequence[Account], rest: str) -> tuple[Account, ...]:
    """A `/v1internal` path is the code-assist wire format and needs an oauth account; any other path needs an api_key account."""
    kind = "oauth" if rest.startswith(CODE_ASSIST_PATH_PREFIX) else "api_key"
    return tuple(account for account in accounts if account.kind == kind)


def inject_gemini(account: Account, headers: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    """An oauth account goes to the code-assist upstream as a Bearer; an api_key account to the API upstream as `x-goog-api-key`."""
    kept = {name: value for name, value in headers.items() if name.lower() not in _DROPPED}
    if account.kind == "api_key":
        return GEMINI_API_UPSTREAM, {**kept, "x-goog-api-key": account.secret}
    return GEMINI_CODE_ASSIST_UPSTREAM, {**kept, "Authorization": f"Bearer {account.secret}"}
