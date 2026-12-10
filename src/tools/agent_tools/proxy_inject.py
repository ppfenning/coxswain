"""How a provider's request is re-credentialed: one pure function per provider, in a table keyed by provider name.

A later provider adds a key to INJECTORS and nothing else.

Claude Code reads the base URL from ANTHROPIC_BASE_URL and sends ANTHROPIC_AUTH_TOKEN as `Authorization: Bearer`; an
API key goes out as `x-api-key`. A lane points ANTHROPIC_BASE_URL at the proxy plus `/claude` and sets
ANTHROPIC_AUTH_TOKEN to its host token. This was NOT checked against an installed Claude Code version: `claude
--version` was refused in the build sandbox on 2026-12-09, so no binary was measured.

A subscription OAuth bearer sent to api.anthropic.com is refused without `anthropic-beta: oauth-2025-04-20`, which
Claude Code's own login path adds and a lane that only sets ANTHROPIC_AUTH_TOKEN does not send. That comes from a
reviewer's recollection and is unverified against the real upstream, so the oauth account adds the header itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

from agent_tools.proxy_accounts import Account
from agent_tools.proxy_inject_gemini import inject_gemini

CLAUDE_UPSTREAM = "https://api.anthropic.com"

# Headers the incoming request carries that must not reach the upstream: the host's own token and the lane's own
# login, and Host, which names the proxy.
_DROPPED = frozenset({"authorization", "x-api-key", "host"})

OAUTH_BETA = "oauth-2025-04-20"

Injector = Callable[[Account, Mapping[str, str]], tuple[str, dict[str, str]]]


def _with_oauth_beta(headers: Mapping[str, str]) -> dict[str, str]:
    """`headers` with OAUTH_BETA added to any `anthropic-beta` value, whatever its case, and listed once."""
    existing = [v for name, v in headers.items() if name.lower() == "anthropic-beta"]
    tokens = [t.strip() for value in existing for t in value.split(",") if t.strip()]
    merged = ",".join([*tokens, OAUTH_BETA] if OAUTH_BETA not in tokens else tokens)
    rest = {name: value for name, value in headers.items() if name.lower() != "anthropic-beta"}
    return {**rest, "anthropic-beta": merged}


def _claude(account: Account, headers: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    kept = {name: value for name, value in headers.items() if name.lower() not in _DROPPED}
    if account.kind == "api_key":
        return CLAUDE_UPSTREAM, {**kept, "x-api-key": account.secret}
    return CLAUDE_UPSTREAM, {**_with_oauth_beta(kept), "Authorization": f"Bearer {account.secret}"}


INJECTORS: Mapping[str, Injector] = MappingProxyType({"claude": _claude, "gemini": inject_gemini})


def inject(provider: str, account: Account, headers: Mapping[str, str]) -> tuple[str, dict[str, str]] | None:
    """(upstream base URL, outgoing headers) for `provider`; None for a provider with no entry."""
    injector = INJECTORS.get(provider)
    return None if injector is None else injector(account, headers)
