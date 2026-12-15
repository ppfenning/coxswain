"""The provider proxy's gate on the store's lane host list. Pure: the edges that read the store live in `cli_proxy`."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping, Sequence

ROWS_TTL_S = 30.0
UNVERIFIED = "store unverified"
DIFFERS = "store differs from the proxy's"


def is_listed_host(name: str, rows: Sequence[Mapping[str, object]]) -> bool:
    """True when a hosts row carries `name`."""
    return any(row.get("name") == name for row in rows)


def store_identity(url: str | None) -> tuple[str, str] | None:
    """(authority, database) of a store URL, credentials left out; None when `url` names no store.

    A sqlite URL has no authority, so its file path is the database.
    """
    if not url or not url.strip():
        return None
    parts = urllib.parse.urlsplit(url.strip())
    try:
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return None
    database = parts.path.strip("/") if host else parts.path
    if not parts.scheme or not database:
        return None
    return (f"{host}:{port}" if port else host, database)


def store_mismatch(own_url: str, host_url: str | None) -> str | None:
    """None when the enrolling host's store is the proxy's own; else the reason to refuse it. Credentials are ignored."""
    theirs = store_identity(host_url)
    if theirs is None:
        return UNVERIFIED
    ours = store_identity(own_url)
    return None if ours is not None and ours == theirs else DIFFERS


def rows_fresh(fetched_at: float | None, now: float, ttl: float = ROWS_TTL_S) -> bool:
    """True while rows fetched at `fetched_at` are younger than `ttl` seconds at `now`."""
    return fetched_at is not None and 0 <= now - fetched_at < ttl
