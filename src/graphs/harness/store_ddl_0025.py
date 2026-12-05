"""Migration 0025: `workers` gains `cartridge_sha`, the cartridge snapshot the worker's last launch built with.

`cox worker status` shows it per worker. A host beat's marker could not: it is one per machine, shared by every worker
there, joined to a worker only when the worker is named for its host, and as old as the last beat. The worker's own
launch writes this column once the snapshot it builds from is in place (`store_phases.record_cartridges`).

Additive (`ADDITIVE = True`): one column with a default, so a build one migration older keeps opening, reading and
writing a store at this version. Its upsert names only the columns it knows, so it leaves `cartridge_sha` as it is,
and a row it inserts gets ''.

On Postgres, 0023's statement trigger on `workers` is replaced, in place and under the same name, by one whose UPDATE
OF list also names `cartridge_sha` (`WATCHED`), so the new column wakes listeners as every other non-beat column does.
"""

from __future__ import annotations

from harness.store_ddl_0021 import notified_columns
from harness.store_ddl_0023 import WATCHED as WATCHED_0023
from harness.store_dialect import Dialect

VERSION = 25
DESCRIPTION = "workers gains cartridge_sha"
ADDITIVE = True
ADDITIVE_EXEMPT = {
    "trigger": (
        "The one CREATE OR REPLACE TRIGGER replaces 0023's cox_notify trigger on workers with the same AFTER ... FOR "
        "EACH STATEMENT trigger calling the same function, its UPDATE OF list one column longer (cartridge_sha). As "
        "0021's, it fires once the statement's rows are written and Postgres ignores what it returns, so it cannot "
        "skip, drop or rewrite an older writer's row; an older writer's statements fire it exactly as before."
    ),
}

# Table and column that the ALTER appends; store_copy reads this 2-tuple shape, matching ddl23/ddl24.
ADDED: tuple[tuple[str, str], ...] = (("workers", "cartridge_sha"),)

# The watched table whose trigger this migration replaces, with its columns from here on (0021's `WATCHED` shape).
WATCHED: tuple[tuple[str, tuple[str, ...]], ...] = (("workers", (*dict(WATCHED_0023)["workers"], "cartridge_sha")),)


def _trigger(table: str, columns: tuple[str, ...]) -> str:
    return (f"CREATE OR REPLACE TRIGGER cox_notify AFTER INSERT OR DELETE OR TRUNCATE OR "
            f"UPDATE OF {', '.join(notified_columns(table, columns))} ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION cox_notify()")


def statements(dialect: Dialect) -> tuple[str, ...]:
    """The one ALTER on both dialects; on Postgres, then, the workers trigger with cartridge_sha in its UPDATE OF list."""
    alters = ("ALTER TABLE workers ADD COLUMN cartridge_sha TEXT NOT NULL DEFAULT ''",)
    if dialect.name != "postgres":
        return alters
    return (*alters, *(_trigger(t, cs) for t, cs in WATCHED))
