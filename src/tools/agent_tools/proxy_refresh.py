"""Keeping an oauth account's login valid from the proxy host: when to refresh, what to send, what to keep.

An oauth entry in the accounts file may carry `refresh_token`, `expires_at` (epoch seconds), `token_url` (this
account's token endpoint) and `client_id`. The refresh token stays in the accounts file on the proxy host.

The default endpoints and the request encodings below were NOT checked against the live providers: no token endpoint
was reachable from the build sandbox on 2026-12-10. They come from recollection of each provider's public oauth
flow, so an account entry's `token_url` or `--token-url` overrides them.

Known gap: the Gemini default (oauth2.googleapis.com/token, no client_secret) will likely be refused with an HTTP 4xx.
That surfaces as a permanent rejection and marks the login invalid. The `cox setup doctor` proxy row or a later task
must verify each default against the installed CLI. Only the fake endpoint in the smoke exercises a refresh today.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

REFRESH_WINDOW_S = 120

TOKEN_URLS: Mapping[str, str] = MappingProxyType({
    "claude": "https://console.anthropic.com/v1/oauth/token",
    "gemini": "https://oauth2.googleapis.com/token",
})

# Providers whose token endpoint takes a JSON body; every other one takes a form.
_JSON_BODY = frozenset({"claude"})


def refresh_due(expires_at: float | None, now: float) -> bool:
    """True when under REFRESH_WINDOW_S seconds remain, or the token has expired. No expiry is never due."""
    return expires_at is not None and expires_at - now < REFRESH_WINDOW_S


def refresh_body(refresh_token: str, client_id: str | None) -> dict[str, str]:
    fields = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    return {**fields, "client_id": client_id} if client_id else fields


def encode_body(provider: str, fields: Mapping[str, str]) -> tuple[bytes, str]:
    """(body bytes, Content-Type) for `provider`'s token endpoint."""
    if provider in _JSON_BODY:
        return json.dumps(dict(fields)).encode("utf-8"), "application/json"
    return urllib.parse.urlencode(fields).encode("ascii"), "application/x-www-form-urlencoded"


def token_url(entry_url: str | None, flag_url: str | None, provider: str) -> str | None:
    """The account's own `token_url`, else the flag's, else the provider's default; None for a provider with none."""
    return entry_url or flag_url or TOKEN_URLS.get(provider)


def merge_refresh(entry: Mapping[str, object], response: Mapping[str, object], now: float) -> dict[str, object] | str:
    """A new entry holding the response's access token and expiry; the reason when the response has no access token.

    The old refresh token is kept when the response carries none. A response with no `expires_in` drops `expires_at`.
    """
    access = response.get("access_token")
    if not isinstance(access, str) or not access:
        return "the token endpoint's answer has no access_token"
    rotated = response.get("refresh_token")
    expires_in = response.get("expires_in")
    kept = {k: v for k, v in entry.items() if k != "expires_at"}
    merged = {
        **kept,
        "access_token": access,
        "refresh_token": rotated if isinstance(rotated, str) and rotated else entry.get("refresh_token"),
    }
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool):
        return {**merged, "expires_at": now + expires_in}
    return merged


@dataclass(frozen=True)
class RefreshFailure:
    """Why a refresh failed. `permanent` is True only for a definitive rejection (HTTP 400 or 401, such as invalid_grant)."""

    reason: str
    permanent: bool


def post_refresh(url: str, body: bytes, content_type: str, timeout: float) -> dict[str, object] | RefreshFailure:
    """Edge. The token endpoint's JSON answer, or the failure. A reason never carries a token.

    Only an HTTP 400 or 401 answer is permanent. Any other status (429, 408, another 4xx, a 5xx), a timeout, a DNS or
    connection error and a malformed body are transient.
    """
    request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": content_type, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return RefreshFailure(f"the token endpoint answered HTTP {exc.code}", exc.code in (400, 401))
    except (OSError, ValueError) as exc:
        return RefreshFailure(f"the token endpoint could not be read: {type(exc).__name__}", False)
    if isinstance(payload, dict):
        return payload
    return RefreshFailure("the token endpoint's answer is not a JSON object", False)
