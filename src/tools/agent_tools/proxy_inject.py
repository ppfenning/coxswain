"""How a provider's request is re-credentialed: one pure function per provider, in a table keyed by provider name.

A later provider adds a key to INJECTORS and nothing else.

Claude Code reads the base URL from ANTHROPIC_BASE_URL and sends ANTHROPIC_AUTH_TOKEN as `Authorization: Bearer`; an
API key goes out as `x-api-key`. A lane points ANTHROPIC_BASE_URL at the proxy plus `/claude` and sets
ANTHROPIC_AUTH_TOKEN to its host token. This was NOT checked against an installed Claude Code version when this was
written: `claude --version` could not be run in the build sandbox. Check it before relying on it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType

from agent_tools.proxy_accounts import Account

CLAUDE_UPSTREAM = "https://api.anthropic.com"

# Headers the incoming request carries that must not reach the upstream: the host's own token and the lane's own
# login, and Host, which names the proxy.
_DROPPED = frozenset({"authorization", "x-api-key", "host"})

Injector = Callable[[Account, Mapping[str, str]], tuple[str, dict[str, str]]]


def _claude(account: Account, headers: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    kept = {name: value for name, value in headers.items() if name.lower() not in _DROPPED}
    credential = (
        {"x-api-key": account.secret} if account.kind == "api_key" else {"Authorization": f"Bearer {account.secret}"}
    )
    return CLAUDE_UPSTREAM, {**kept, **credential}


INJECTORS: Mapping[str, Injector] = MappingProxyType({"claude": _claude})


def inject(provider: str, account: Account, headers: Mapping[str, str]) -> tuple[str, dict[str, str]] | None:
    """(upstream base URL, outgoing headers) for `provider`; None for a provider with no entry."""
    injector = INJECTORS.get(provider)
    return None if injector is None else injector(account, headers)
