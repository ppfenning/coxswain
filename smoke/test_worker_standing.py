"""`cox worker status` reads a worker as up, stale or gone from the age of its beat, not from the state it stored.

A `workers` row is written the way another machine's worker writes it, its beat is aged in the store, and the real
entry point is run: the text line and the JSON must agree. A new worker taking the row over on the same name beats it
now, so it reads up again. The names are placeholders.
"""

from __future__ import annotations

import json

import pytest

psycopg = pytest.importorskip("psycopg")

_CLOCK = "to_char(now() AT TIME ZONE 'UTC' - make_interval(secs => %s), 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')"


def _register(sandbox, name: str, machine: str, age_s: int) -> None:
    """The row `name` has on `machine`, last beaten `age_s` seconds before the store's now."""
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        conn.execute(
            "INSERT INTO workers (name, capabilities_json, lanes, threads, state, version, doctor_json, doctor_at, "
            f"started_at, beat_at, machine_id) VALUES (%s, '[\"docker\"]', 2, 0, 'up', '', '{{}}', '', '', {_CLOCK}, %s)",
            (name, age_s, machine),
        )


def _age(sandbox, name: str, age_s: int) -> None:
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        conn.execute(f"UPDATE workers SET beat_at = {_CLOCK} WHERE name = %s", (age_s, name))


def _take_over(sandbox, name: str, machine: str) -> None:
    """What another machine's `register` writes when it takes the row of `name` over: its own machine, beaten now."""
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        conn.execute(f"UPDATE workers SET machine_id = %s, state = 'up', beat_at = {_CLOCK} WHERE name = %s", (machine, 0, name))


def _read(sandbox, name: str) -> tuple[str, dict]:
    """The text line of worker `name` and its JSON row, from the two forms of `cox worker status`."""
    text = sandbox.cox("worker", "status", cwd=sandbox.workspace)
    assert text.returncode == 0, text.stdout + text.stderr
    data = sandbox.cox("worker", "status", "--json", cwd=sandbox.workspace)
    assert data.returncode == 0, data.stdout + data.stderr
    (line,) = [ln for ln in text.stdout.splitlines() if ln.startswith(f"worker {name}:")]
    (row,) = [w for w in json.loads(data.stdout)["workers"] if w["name"] == name]
    return line, row


def test_worker_status_reads_up_then_stale_then_gone_from_the_beat_age_and_up_again_when_taken_over(sandbox):
    assert sandbox.cox("worker", "status", cwd=sandbox.workspace).returncode == 0  # the store, migrated
    _register(sandbox, "host-a", "machine-a", 20)

    line, row = _read(sandbox, "host-a")
    assert line.startswith("worker host-a: up, 2 lane(s), [docker], beat "), line
    assert (row["state"], row["counted_lanes"]) == ("up", 2) and 20 <= row["beat_age_s"] < 60, row
    assert "s ago), machine machine-a" in line, line  # the two calls read the store's clock a moment apart

    _age(sandbox, "host-a", 120)
    line, row = _read(sandbox, "host-a")
    assert line.startswith("worker host-a: stale, 2 lane(s)") and "(2m0" in line and " ago)" in line, line
    assert (row["state"], row["counted_lanes"]) == ("stale", 0) and 120 <= row["beat_age_s"] < 160, row

    _age(sandbox, "host-a", 3 * 86400)
    line, row = _read(sandbox, "host-a")
    assert line.startswith("worker host-a: gone, 2 lane(s)") and "(3d00h ago)" in line, line
    assert (row["state"], row["counted_lanes"]) == ("gone", 0) and row["beat_age_s"] >= 3 * 86400, row

    _take_over(sandbox, "host-a", "machine-b")
    line, row = _read(sandbox, "host-a")
    assert line.startswith("worker host-a: up, 2 lane(s)") and line.endswith(", machine machine-b"), line
    assert (row["state"], row["counted_lanes"]) == ("up", 2), row
