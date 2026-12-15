"""Host command handlers: the hosts table as rows, each write a function of the connection and `now`.

An unknown host is None, not an error. Nothing here reads the clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from harness.store_dialect import POSTGRES, Cell, Connection, Json, JsonObject, json_load, json_text
from harness.store_types import HostRow

__all__ = ["HOST_STATES", "host_beat", "host_delete", "host_list", "host_set_state", "host_upsert", "update_host_login"]

HOST_STATES = ("active", "draining", "offline", "deploy_only", "unreachable")
HOST_COLUMNS = ("name", "ssh", "capacity", "state", "beat_at", "versions_json", "updated_at", "updated_by")
HOST_KEY = ("name",)


def _row(values: tuple[Cell, ...]) -> HostRow:
    return cast(
        HostRow, {c: json_load(v) if c == "versions_json" else v for c, v in zip(HOST_COLUMNS, values, strict=True)}
    )


def _find(conn: Connection, name: str) -> HostRow | None:
    mark = conn.dialect.placeholder
    found = conn.query_all(f"SELECT {', '.join(HOST_COLUMNS)} FROM hosts WHERE name = {mark}", [name])
    return _row(found[0]) if found else None


def _find_for_update(conn: Connection, name: str) -> HostRow | None:
    mark = conn.dialect.placeholder
    lock = " FOR UPDATE" if conn.dialect is POSTGRES else ""
    found = conn.query_all(f"SELECT {', '.join(HOST_COLUMNS)} FROM hosts WHERE name = {mark}{lock}", [name])
    return _row(found[0]) if found else None


def host_upsert(conn: Connection, name: str, ssh: str, capacity: int, state: str, by: str, now: str) -> HostRow:
    """Insert or overwrite the row. beat_at and versions_json stay as they were, "" and {} on insert."""
    mark = conn.dialect.placeholder
    sql = (
        f"INSERT INTO hosts ({', '.join(HOST_COLUMNS)}) VALUES ({', '.join([mark] * len(HOST_COLUMNS))}) "
        "ON CONFLICT (name) DO UPDATE SET "
        "ssh = excluded.ssh, capacity = excluded.capacity, state = excluded.state, "
        "updated_at = excluded.updated_at, updated_by = excluded.updated_by"
    )
    with conn.transaction():
        conn.execute(sql, [name, ssh, capacity, state, "", json_text({}), now, by])
        found = _find(conn, name)
    if found is None:
        raise RuntimeError(f"hosts row {name!r} missing after upsert")
    return found


def _carry_back_at(incoming: Mapping[str, Json], stored: Mapping[str, Json]) -> JsonObject:
    """Keep the stored host_back_at when the incoming versions lack it."""
    if "host_back_at" not in incoming and "host_back_at" in stored:
        return {**incoming, "host_back_at": stored["host_back_at"]}
    return dict(incoming)


def host_beat(conn: Connection, name: str, versions: Mapping[str, Json], now: str) -> HostRow | None:
    """Set beat_at and versions_json; an unreachable host also becomes active, by beat, with host_back_at."""
    mark = conn.dialect.placeholder
    with conn.transaction():
        found = _find(conn, name)
        if found is None:
            return None
        carried = _carry_back_at(versions, found["versions_json"])
        # The read above takes no row lock. An operator may set the state between it and the write, so the restore
        # re-checks state in its WHERE clause; Postgres re-evaluates that against the committed row. A restore
        # that matches no row falls through to the plain write, which leaves state alone.
        restored = found["state"] == "unreachable" and conn.execute(
            f"UPDATE hosts SET beat_at = {mark}, versions_json = {mark}, state = {mark}, updated_at = {mark},"
            f" updated_by = {mark} WHERE name = {mark} AND state = {mark}",
            [now, json_text({**carried, "host_back_at": now}), "active", now, "beat", name, "unreachable"],
        )
        if not restored:
            conn.execute(
                f"UPDATE hosts SET beat_at = {mark}, versions_json = {mark} WHERE name = {mark}",
                [now, json_text(carried), name],
            )
        return _find(conn, name)


def host_set_state(conn: Connection, name: str, state: str, by: str, now: str) -> HostRow | None:
    """Rewrite state, updated_at and updated_by only."""
    mark = conn.dialect.placeholder
    with conn.transaction():
        changed = conn.execute(
            f"UPDATE hosts SET state = {mark}, updated_at = {mark}, updated_by = {mark} WHERE name = {mark}",
            [state, now, by, name],
        )
        return _find(conn, name) if changed else None


def _merge_login(versions: Mapping[str, Json], login: Mapping[str, Json]) -> JsonObject:
    """Keys in login win; keys it does not carry stay. Neither argument is changed."""
    return {**versions, **login}


def update_host_login(conn: Connection, name: str, login: Mapping[str, Json]) -> bool:
    """Merge login into versions_json and write that column only. False when no host has the name."""
    # Login does not survive a beat: host_beat replaces versions_json wholesale. On Postgres the read takes
    # FOR UPDATE so concurrent login updates serialize rather than overwrite each other.
    mark = conn.dialect.placeholder
    with conn.transaction():
        found = _find_for_update(conn, name)
        if found is None:
            return False
        conn.execute(
            f"UPDATE hosts SET versions_json = {mark} WHERE name = {mark}",
            [json_text(_merge_login(found["versions_json"], login)), name],
        )
        return True


def host_delete(conn: Connection, name: str) -> HostRow | None:
    """Delete a draining host's row and return it as it was; None, with nothing deleted, when no host has the name
    or the host is in any other state. The state is checked in the DELETE itself, so a host that was activated
    after the caller read it is kept."""
    mark = conn.dialect.placeholder
    with conn.transaction():
        found = _find(conn, name)
        if found is None or found["state"] != "draining":
            return None
        deleted = conn.execute(f"DELETE FROM hosts WHERE name = {mark} AND state = {mark}", [name, "draining"])
        return found if deleted else None


def host_list(conn: Connection) -> list[HostRow]:
    return [_row(r) for r in conn.query_all(f"SELECT {', '.join(HOST_COLUMNS)} FROM hosts ORDER BY name")]
