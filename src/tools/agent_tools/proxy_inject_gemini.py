"""The Gemini entry of the proxy's provider table: re-credential a forwarded request with the account's own login.

A lane points CODE_ASSIST_ENDPOINT (subscription login) or GOOGLE_GEMINI_BASE_URL (API key) at the proxy plus `/gemini`. Not measured: `gemini --version` was refused in the build sandbox on 2026-12-09, so no CLI (0.72.1 at the time of writing) was checked for which variable its login honours.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_tools.proxy_accounts import Account

GEMINI_CODE_ASSIST_UPSTREAM = "https://cloudcode-pa.googleapis.com"
GEMINI_API_UPSTREAM = "https://generativelanguage.googleapis.com"

# The host's own token, the lane's own login in either header form, and Host, which names the proxy.
_DROPPED = frozenset({"authorization", "x-goog-api-key", "x-api-key", "host"})


def inject_gemini(account: Account, headers: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    """An oauth account goes to the code-assist upstream as a Bearer; an api_key account to the API upstream as `x-goog-api-key`."""
    kept = {name: value for name, value in headers.items() if name.lower() not in _DROPPED}
    if account.kind == "api_key":
        return GEMINI_API_UPSTREAM, {**kept, "x-goog-api-key": account.secret}
    return GEMINI_CODE_ASSIST_UPSTREAM, {**kept, "Authorization": f"Bearer {account.secret}"}
