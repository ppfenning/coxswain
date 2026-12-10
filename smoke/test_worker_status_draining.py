"""`cox worker status` through the installed `cox` and a real store: a draining worker's line names the run holding its
claim while the lane's lease is live and reads drained once it has expired, in the text and the `--json` forms. The command
writes nothing."""

from __future__ import annotations

import json
import socket

import psycopg

HOST = socket.gethostname()
LATER = "2099-01-01T00:00:00Z"


def _ok(done):
    assert done.returncode == 0, done.stdout + done.stderr
    return done


def _sql(url: str, statement: str, *args: str) -> None:
    with psycopg.connect(url, connect_timeout=10, autocommit=True) as conn:
        conn.execute(statement, args)


def _line(machine) -> str:
    done = _ok(machine.cox("worker", "status"))
    return next(line for line in done.stdout.splitlines() if line.startswith(f"worker {HOST}: "))


def _draining(machine) -> dict:
    return json.loads(_ok(machine.cox("worker", "status", "--json")).stdout)["draining"]


def test_worker_status_shows_a_draining_worker_with_its_claim_and_then_drained(sandbox):
    _ok(sandbox.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    _sql(
        sandbox.store_url,
        "INSERT INTO workers (name, capabilities_json, lanes, threads, state, version, doctor_json, doctor_at, started_at, beat_at) "
        "VALUES (%s, '[]', 2, 1, 'up', 'smoke', '[]', '', %s, %s)",
        HOST, LATER, LATER,
    )
    _sql(sandbox.store_url, "INSERT INTO runs (run_id, launched_at, host) VALUES ('ship-1', '2026-12-01T00:00:00Z', %s)", HOST)
    _sql(
        sandbox.store_url,
        "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES ('runs:ship', 'lane', 1, '2026-12-01T00:00:00Z', %s)",
        LATER,
    )
    assert _line(sandbox).startswith(f"worker {HOST}: up, 2 lane(s)")
    assert _draining(sandbox) == {}
    _ok(sandbox.cox("host", "drain", HOST))
    assert _line(sandbox).startswith(f"worker {HOST}: draining, 1 claim(s) left: ship-1, ")
    assert _draining(sandbox) == {HOST: ["ship-1"]}
    _sql(sandbox.store_url, "UPDATE leases SET expires_at = '1970-01-01T00:00:00Z' WHERE name = 'runs:ship'")
    assert _line(sandbox).startswith(f"worker {HOST}: drained, ")
    assert _draining(sandbox) == {HOST: []}
