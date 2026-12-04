"""Cartridge snapshots in the store: put one under its sha, get it back. Nothing here reads a file or a cartridge."""

from __future__ import annotations

from harness.store_dialect import Connection, insert_ignore

_COLUMNS = ("sha", "at", "by", "files_json")


def put(conn: Connection, sha: str, at: str, by: str, files_json: str) -> bool:
    """Store a snapshot. False when this sha is already there: the same files are never stored twice."""
    return conn.execute(insert_ignore(conn.dialect, "cartridge_snapshots", _COLUMNS, ("sha",)), (sha, at, by, files_json)) == 1


def get(conn: Connection, sha: str) -> str | None:
    """The snapshot's files as stored, None when no snapshot has this sha."""
    p = conn.dialect.placeholder
    row = conn.query_one(f"SELECT files_json FROM cartridge_snapshots WHERE sha = {p}", (sha,))
    return None if row is None else str(row[0])


def touch(conn: Connection, sha: str, at: str) -> None:
    """A repeat publish of a stored sha: its `at` moves forward to `at`, never back, so a revert makes it the latest."""
    p = conn.dialect.placeholder
    conn.execute(f"UPDATE cartridge_snapshots SET at = {p} WHERE sha = {p} AND at < {p}", (at, sha, at))


def latest(conn: Connection) -> str | None:
    """The sha of the snapshot most recently published, a republish of an older sha counting (newest `at`, then sha), None when none was.
    `at` has one-second resolution, so two publishes in the same second tie and the larger sha wins, not the later publish."""
    row = conn.query_one("SELECT sha FROM cartridge_snapshots ORDER BY at DESC, sha DESC LIMIT 1", ())
    return None if row is None else str(row[0])


def has(conn: Connection, sha: str) -> bool:
    p = conn.dialect.placeholder
    return conn.query_one(f"SELECT 1 FROM cartridge_snapshots WHERE sha = {p}", (sha,)) is not None
