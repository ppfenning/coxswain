"""`cox worker status` and `cox setup doctor` show the cartridge snapshot a worker built with, end to end.

A real installed `cox` against the test's store. A phase is queued after a cartridge change and a worker whose own copy
is stale runs it with `cox worker once`; this machine's host row then beats. The status line must name the snapshot the
worker built with, not its stale copy, and the doctor's `lane host cartridges` row must warn about the stale copy and
not about the build. When the chair publishes newer cartridges the row must warn and name the host. The row's rules have unit tests in
src/tools/tests/test_doctor.py. `cox setup doctor --json` is the command that reaches the row.
"""

import json
import socket

import pytest

from smoke.test_worker_cartridge_snapshot import _beat_after_a_stale_worker_built

pytest.importorskip("psycopg")


def _row(sandbox):
    doctor = sandbox.cox("setup", "doctor", "--json", timeout=300)
    return next(r for r in json.loads(doctor.stdout)["rows"] if r["check"] == "lane host cartridges")


def test_the_status_and_the_doctor_follow_the_snapshot_a_stale_worker_built_with(launchable, repo):
    sandbox = launchable.sandbox
    name = socket.gethostname()
    built, folder = _beat_after_a_stale_worker_built(launchable)

    status = sandbox.cox("worker", "status")
    assert status.returncode == 0, status.stdout + status.stderr
    line = next(row for row in status.stdout.splitlines() if row.startswith(f"worker {name}:"))
    assert line.endswith(f"cartridges {built}"), status.stdout

    stale = _row(sandbox)
    assert stale["warn"] is True and f"{name}'s own workspace cartridges" in stale["detail"], stale
    assert f"{name} holds cartridges" not in stale["detail"], "the worker built with the chair's latest published cartridges"

    (folder / "team" / "cartridge.yaml").write_text("k: newer\n", encoding="utf-8")
    published = sandbox.cox("route", "cartridges", "publish", "--into", str(folder))
    assert published.returncode == 0, published.stdout + published.stderr
    newer = published.stdout.strip().splitlines()[-1]
    assert newer != built
    row = _row(sandbox)
    assert row["warn"] is True and name in row["detail"] and newer[:12] in row["detail"], row
