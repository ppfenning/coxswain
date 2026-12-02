"""`cox worker status` and `cox setup doctor` show the cartridge snapshot a lane host holds, end to end.

A real installed `cox` against the test's store. The chair publishes new cartridges. `host-a` beat holding an older
snapshot, as a worker with a stale local copy does. The status line must name the sha the host last fetched, and the
doctor's `lane host cartridges` row must warn and name the host. The row's rules have unit tests in
src/tools/tests/test_doctor.py. `cox setup doctor --json` is the command that reaches the row.
"""

import hashlib
import json

import pytest

psycopg = pytest.importorskip("psycopg")

HOST = "host-a"
BEAT = "2026-12-01T00:00:00Z"
OLD = hashlib.sha256(b"old cartridges").hexdigest()


def _beat(sandbox, snapshot: dict) -> None:
    added = sandbox.cox("host", "add", HOST, "--ssh", "host-a.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr
    done = sandbox.harness(
        "harness.store_cli", "--store-url", sandbox.store_url, "host", "beat", HOST,
        "--versions", json.dumps({"cartridge_snapshot": snapshot}),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        conn.execute(
            "INSERT INTO workers (name, capabilities_json, lanes, threads, state, version, doctor_json, doctor_at, "
            "started_at, beat_at, machine_id) VALUES (%s, '[]', 1, 0, 'up', '', '{}', %s, %s, %s, 'machine-a')",
            (HOST, BEAT, BEAT, BEAT),
        )


def test_a_stale_host_is_shown_by_worker_status_and_warned_by_the_doctor(sandbox):
    (sandbox.workspace / "runs").mkdir(parents=True, exist_ok=True)
    sandbox.write("cartridges/team/cartridge.yaml", "k: new\n")
    published = sandbox.cox("route", "cartridges", "publish", "--into", str(sandbox.workspace / "cartridges"))
    assert published.returncode == 0, published.stdout + published.stderr
    new = published.stdout.strip().splitlines()[-1]
    assert new != OLD
    _beat(sandbox, {"fetched": OLD, "on_disk": OLD})

    status = sandbox.cox("worker", "status")
    assert status.returncode == 0, status.stdout + status.stderr
    assert f"worker {HOST}: up" in status.stdout and f"cartridges {OLD}" in status.stdout, status.stdout

    doctor = sandbox.cox("setup", "doctor", "--json", timeout=300)
    row = next(r for r in json.loads(doctor.stdout)["rows"] if r["check"] == "lane host cartridges")
    assert row["warn"] is True and HOST in row["detail"] and new[:12] in row["detail"], row
