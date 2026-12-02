"""`cox worker status` reads a worker as up, stale or gone from the age of its beat, not from the state it stored.

A `workers` row is written the way another machine's worker writes it (`register_worker`), its beat is aged in the
store, and the real entry point is run: the text line and the JSON must agree. A real `cox worker once` of this machine
on the same name then takes the gone row over and beats it now. The names are placeholders.
"""

from __future__ import annotations

import json

import pytest

from smoke.conftest import register_worker

psycopg = pytest.importorskip("psycopg")


def _age(sandbox, name: str, age_s: int) -> None:
    """Write the row `name` again with its last beat `age_s` seconds before the store's now."""
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        conn.execute("DELETE FROM workers WHERE name = %s", (name,))
    register_worker(sandbox, name, 2, age_s, "machine-a", ["docker"])


def _read(sandbox, name: str) -> tuple[str, dict]:
    """The text line of worker `name` and its JSON row, from the two forms of `cox worker status`."""
    text = sandbox.cox("worker", "status", cwd=sandbox.workspace)
    assert text.returncode == 0, text.stdout + text.stderr
    data = sandbox.cox("worker", "status", "--json", cwd=sandbox.workspace)
    assert data.returncode == 0, data.stdout + data.stderr
    (line,) = [ln for ln in text.stdout.splitlines() if ln.startswith(f"worker {name}:")]
    (row,) = [w for w in json.loads(data.stdout)["workers"] if w["name"] == name]
    return line, row


def test_worker_status_reads_up_then_stale_then_gone_from_the_beat_age_and_is_taken_over_by_a_real_worker(sandbox):
    assert sandbox.cox("worker", "status", cwd=sandbox.workspace).returncode == 0  # the store, migrated
    register_worker(sandbox, "host-a", 2, 20, "machine-a", ["docker"])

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

    # this machine's worker registers the name through the real command: the gone row is taken over, not refused
    once = sandbox.cox("worker", "once", "--name", "host-a", cwd=sandbox.workspace)
    assert once.returncode == 0, once.stdout + once.stderr
    line, row = _read(sandbox, "host-a")
    assert "machine machine-a" not in line and ", machine " in line, line
    assert row["machine_id"] not in ("", "machine-a") and row["beat_age_s"] < 60, row
