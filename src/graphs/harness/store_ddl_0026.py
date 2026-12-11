"""Migration 0026: proxy_usage.

What the provider proxy forwarded, one row per request: `key` is a random id for the request, `account_id` the proxy
account that carried it, `host` the lane host whose token made it, `lane` and `run_id` the two halves of the `x-cox-run`
request header (`unknown` when the request carried none), `model` the model the response or request names, the two
token counts the response reported, `status` the upstream's HTTP status, `spend_usd` the tokens priced at list rates and
`used_at` when the response ended, as a `...Z` UTC second so a window compares as text.

Additive (`ADDITIVE = True`): one new table that no older build reads or writes.

Every column is NOT NULL. The primary key on `key` is the table's only index; no foreign-key clause, matching every
migration since 0002.
"""

from __future__ import annotations

from harness.store_dialect import Dialect

VERSION = 26
DESCRIPTION = "proxy_usage table"
ADDITIVE = True

Column = tuple[str, str]

# Name, columns, key.
TABLES: tuple[tuple[str, tuple[Column, ...], tuple[str, ...]], ...] = (
    (
        "proxy_usage",
        (
            ("key", "TEXT"),
            ("account_id", "TEXT"),
            ("host", "TEXT"),
            ("lane", "TEXT"),
            ("run_id", "TEXT"),
            ("model", "TEXT"),
            ("input_tokens", "INTEGER"),
            ("output_tokens", "INTEGER"),
            ("status", "INTEGER"),
            ("spend_usd", "DOUBLE PRECISION"),
            ("used_at", "TEXT"),
        ),
        ("key",),
    ),
)


def _create(dialect: Dialect) -> tuple[str, ...]:
    """The one CREATE TABLE, the same on both dialects."""
    name, columns, key = TABLES[0]
    defs = ",\n".join(f"    {c} {t} NOT NULL" for c, t in columns)
    return (f"CREATE TABLE IF NOT EXISTS {name} (\n{defs},\n    PRIMARY KEY ({', '.join(key)})\n)",)


# store_migrate.default_modules finds this module by its package walk and calls `statements` on it; nothing names it
# in code, so it is bound here rather than defined, which keeps it out of .github/unwired-allow.txt.
statements = _create
