"""Migration 0024: `phase_queue` gains `cartridge_sha`, the snapshot the chair published when it queued the phase.

A worker's claim returns the row, so the launch builds with that digest and not with whichever snapshot is latest when
the claim happens. A row queued before this migration, or with nothing published, holds '' and the launch falls back to
the latest published snapshot.

Additive (`ADDITIVE = True`): one column with a default, so a build one migration older keeps opening, reading and
writing a store at this version. Its insert names only the columns it knows, so a row it queues gets ''.

On Postgres, 0021's statement trigger on `phase_queue` fires on an UPDATE OF every column but the heartbeat columns, as
the columns stood then. It is replaced, in place and under the same name, by one whose UPDATE OF list also names
`cartridge_sha` (`WATCHED`), as 0023 did for `workers`. A worker's own heartbeat still wakes nobody.
"""

from __future__ import annotations

from harness.store_ddl_0021 import WATCHED as WATCHED_0021
from harness.store_ddl_0021 import notified_columns
from harness.store_dialect import Dialect

VERSION = 24
DESCRIPTION = "phase_queue gains cartridge_sha"
ADDITIVE = True
ADDITIVE_EXEMPT = {
    "trigger": (
        "The one CREATE OR REPLACE TRIGGER replaces 0021's cox_notify trigger on phase_queue with the same AFTER ... "
        "FOR EACH STATEMENT trigger calling the same function, its UPDATE OF list one column longer (cartridge_sha). "
        "As 0021's, it fires once the statement's rows are written and Postgres ignores what it returns, so it "
        "cannot skip, drop or rewrite an older writer's row; an older writer's statements fire it exactly as before."
    ),
}

# Table, column, type, the column's tail after its type.
_COLUMNS: tuple[tuple[str, str, str, str], ...] = (("phase_queue", "cartridge_sha", "TEXT", " NOT NULL DEFAULT ''"),)

# Table and column that the ALTERs append; store_copy reads this 2-tuple shape, matching ddl20/ddl23.
ADDED: tuple[tuple[str, str], ...] = tuple((t, c) for t, c, _, _ in _COLUMNS)

# The watched table whose trigger this migration replaces, with its columns from here on (0021's `WATCHED` shape).
WATCHED: tuple[tuple[str, tuple[str, ...]], ...] = (("phase_queue", (*dict(WATCHED_0021)["phase_queue"], "cartridge_sha")),)


def _trigger(table: str, columns: tuple[str, ...]) -> str:
    return (f"CREATE OR REPLACE TRIGGER cox_notify AFTER INSERT OR DELETE OR TRUNCATE OR "
            f"UPDATE OF {', '.join(notified_columns(table, columns))} ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION cox_notify()")


def statements(dialect: Dialect) -> tuple[str, ...]:
    """The one ALTER on both dialects; on Postgres, then, the phase_queue trigger with cartridge_sha in its UPDATE OF list."""
    alters = tuple(f"ALTER TABLE {t} ADD COLUMN {c} {k}{tail}" for t, c, k, tail in _COLUMNS)
    if dialect.name != "postgres":
        return alters
    return (*alters, *(_trigger(t, cs) for t, cs in WATCHED))
