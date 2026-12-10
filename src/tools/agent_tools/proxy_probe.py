"""The host beat's view of the provider proxy: reachable, enrolled, and each account's login validity."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Mapping

HEALTH_PATH = "/health"
NOT_ENROLLED_STATUSES = (401, 403)


def proxy_record(status: int | None, body: Mapping[str, object] | None, error: str | None = None) -> dict[str, object]:
    """The proxy's state from one health reply. A `status` of None is a connection failure, which `error` names.

    A 401 or 403 means the proxy answered and refused this host's token: reachable, not enrolled.
    """
    if status is None:
        return {"reachable": False, "enrolled": False, "accounts": [], "error": error or "no reply"}
    listed = body.get("accounts") if status == 200 and body else None
    accounts = [
        {"id": str(a.get("id")), "login_valid": a.get("login_valid") is True, "reason": a.get("reason")}
        for a in listed if isinstance(a, Mapping)
    ] if isinstance(listed, list) else []
    return {"reachable": True, "enrolled": status not in NOT_ENROLLED_STATUSES, "accounts": accounts, "error": None}


def half_configured_record() -> dict[str, object]:
    """The record for a host that sets one of COX_PROXY_URL and COX_PROXY_TOKEN: it names a proxy it cannot use."""
    return {
        "reachable": False, "enrolled": False, "accounts": [], "configured": False,
        "error": "half-configured: set both COX_PROXY_URL and COX_PROXY_TOKEN",
    }


def probe_proxy(url: str, token: str, timeout: float = 3.0) -> dict[str, object]:
    """Edge. One authenticated `GET /health` with a short timeout, turned into a record by `proxy_record`."""
    request = urllib.request.Request(f"{url.rstrip('/')}{HEALTH_PATH}", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return proxy_record(response.status, _json_object(response.read()))
    except urllib.error.HTTPError as exc:
        return proxy_record(exc.code, None)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return proxy_record(None, None, str(exc))


def _json_object(raw: bytes) -> dict[str, object] | None:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
