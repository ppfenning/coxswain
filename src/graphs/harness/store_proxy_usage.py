"""The `proxy_usage` table's one write: a row per request the provider proxy forwarded (migration 0026)."""

from __future__ import annotations

from collections.abc import Mapping

from harness.store_ddl_0026 import TABLES
from harness.store_dialect import Cell, Connection, insert_ignore

__all__ = ["record_usage_on"]

_NAME, _COLUMNS, _KEY = TABLES[0]
COLUMNS = tuple(c for c, _ in _COLUMNS)


def record_usage_on(conn: Connection, row: Mapping[str, Cell]) -> bool:
    """Insert `row`; True when it was new. A repeat of a `key` leaves the stored row as it is."""
    statement = insert_ignore(conn.dialect, _NAME, COLUMNS, _KEY)
    with conn.transaction():
        return conn.execute(statement, [row[c] for c in COLUMNS]) > 0
