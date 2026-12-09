"""`cox worker hosts` through the installed `cox` and a real store: a draining host reads draining while a lane holds
a claim, and drained once the lane has ended. The command writes nothing."""

from __future__ import annotations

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
    done = _ok(machine.cox("worker", "hosts"))
    return next(line for line in done.stdout.splitlines() if line.startswith(f"{HOST} "))


def test_worker_hosts_shows_a_draining_host_with_its_claim_and_then_drained(sandbox):
    _ok(sandbox.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    _sql(sandbox.store_url, "INSERT INTO runs (run_id, launched_at, host) VALUES ('ship-1', '2026-12-01T00:00:00Z', %s)", HOST)
    _sql(
        sandbox.store_url,
        "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES ('runs:ship', 'lane', 1, '2026-12-01T00:00:00Z', %s)",
        LATER,
    )
    _ok(sandbox.cox("host", "drain", HOST))
    assert _line(sandbox) == f"{HOST}  draining  1 claim: ship-1"
    _sql(sandbox.store_url, "UPDATE leases SET expires_at = '1970-01-01T00:00:00Z' WHERE name = 'runs:ship'")
    assert _line(sandbox) == f"{HOST}  drained"
