"""`cox chair status` counts the lanes of up phase workers only, from the same `workers` rows `cox worker status` reads.

An up worker with 3 lanes and a stale one with 2 are written into the store, and the real entry point is run: the
counted capacity reads 3 and the stale worker is named with its beat age. The exit code stays what the queue kinds say.
The names are placeholders.
"""

from __future__ import annotations

import re

import pytest

psycopg = pytest.importorskip("psycopg")

_CLOCK = "to_char(now() AT TIME ZONE 'UTC' - make_interval(secs => %s), 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')"


def _register(sandbox, name: str, lanes: int, age_s: int) -> None:
    """The row `name`, with `lanes` lanes, last beaten `age_s` seconds before the store's now."""
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        conn.execute(
            "INSERT INTO workers (name, capabilities_json, lanes, threads, state, version, doctor_json, doctor_at, "
            f"started_at, beat_at, machine_id) VALUES (%s, '[]', %s, 0, 'up', '', '{{}}', '', '', {_CLOCK}, %s)",
            (name, lanes, age_s, f"machine-{name}"),
        )


def test_chair_status_counts_the_up_worker_and_names_the_stale_one_with_its_beat_age(sandbox):
    clean = sandbox.cox("chair", "status")
    assert clean.returncode == 0 and "phase workers" not in clean.stdout, clean.stdout + clean.stderr

    _register(sandbox, "host-a", 3, 20)
    _register(sandbox, "host-b", 2, 120)
    done = sandbox.cox("chair", "status")
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert "phase workers:" in out and re.search(r"host-a: up, 3 lane\(s\), beat \d+s ago", out), out
    assert re.search(r"host-b: stale, 2 lane\(s\), beat 2m\d\ds ago", out), out
    (capacity,) = [ln for ln in out.splitlines() if "counted capacity" in ln]
    assert capacity.startswith("  counted capacity: 3 lane(s); left out: host-b stale (beat 2m"), capacity
