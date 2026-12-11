"""The `proxy_usage` table's one write: a row per request the provider proxy forwarded (migration 0026)."""

from __future__ import annotations

from collections.abc import Mapping

from harness.store_ddl_0026 import TABLES
from harness.store_dialect import Cell, Connection, insert_ignore

__all__ = ["account_spend_on", "record_usage_on"]

_NAME, _COLUMNS, _KEY = TABLES[0]
COLUMNS = tuple(c for c, _ in _COLUMNS)


def record_usage_on(conn: Connection, row: Mapping[str, Cell]) -> bool:
    """Insert `row`; True when it was new. A repeat of a `key` leaves the stored row as it is."""
    statement = insert_ignore(conn.dialect, _NAME, COLUMNS, _KEY)
    with conn.transaction():
        return conn.execute(statement, [row[c] for c in COLUMNS]) > 0


def account_spend_on(conn: Connection, account_id: str, since: str) -> float:
    """The USD an account spent from `since` (a `...Z` UTC second, compared as text) on; 0.0 when it has no rows."""
    mark = conn.dialect.placeholder
    row = conn.query_one(
        f"SELECT COALESCE(SUM(spend_usd), 0) FROM {_NAME} WHERE account_id = {mark} AND used_at >= {mark}",
        (account_id, since),
    )
    return float(row[0]) if row and row[0] is not None else 0.0
