"""`cox worker restart --when-idle` through the installed `cox`, a real store and a stand-in service manager.

The unit tests drive the edge with a fake clock and runner. Here the real command polls the store's live lanes, runs
`systemctl` or `launchctl` from a stand-in on PATH that only records its argv, and leaves the host row where the
store shows it: active, on the success path, on the timeout path, and after a SIGTERM during the wait.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import psycopg

HOST = socket.gethostname()  # `cox worker restart` drains this machine's own host
UNIT = "worker-unit"
LATER = "2099-01-01T00:00:00Z"


def _ok(done):
    assert done.returncode == 0, done.stdout + done.stderr
    return done


def _rows(sandbox) -> dict[str, dict]:
    done = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", "list")
    assert done.returncode == 0, done.stderr
    return {row["name"]: row for row in json.loads(done.stdout)}


def _sql(url: str, statement: str, *args: str) -> None:
    with psycopg.connect(url, connect_timeout=10, autocommit=True) as conn:
        conn.execute(statement, args)


def _stand_in(sandbox, tmp_path: Path, exit_code: int = 0):
    """The sandbox with a `systemctl` and a `launchctl` first on PATH that append their argv to a file, and that file."""
    bin_dir, record = tmp_path / "stand-in-bin", tmp_path / "service-manager.log"
    bin_dir.mkdir()
    for tool in ("systemctl", "launchctl"):
        script = bin_dir / tool
        script.write_text(f'#!/bin/sh\necho "{tool} $*" >> \'{record}\'\nexit {exit_code}\n', encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    env = {**sandbox.env, "PATH": f"{bin_dir}:{sandbox.env['PATH']}"}
    return replace(sandbox, env=env), record


def _lane_in_flight(sandbox, name: str) -> None:
    """A live lease `runs:<name>` and its run row on HOST, as a running lane leaves them."""
    _sql(sandbox.store_url, "INSERT INTO runs (run_id, launched_at, host) VALUES (%s, '2026-12-01T00:00:00Z', %s)", f"{name}-1", HOST)
    _sql(
        sandbox.store_url,
        "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES (%s, 'lane', 1, '2026-12-01T00:00:00Z', %s)",
        f"runs:{name}", LATER,
    )


def _end_lane(sandbox, name: str) -> None:
    _sql(sandbox.store_url, "UPDATE leases SET expires_at = '1970-01-01T00:00:00Z' WHERE name = %s", f"runs:{name}")


def _steps(out: str) -> list[str]:
    return [line.split(" ")[0] for line in out.splitlines()]


def test_restart_waits_for_the_lane_to_end_then_restarts_and_leaves_the_host_active(sandbox, tmp_path):
    machine, record = _stand_in(sandbox, tmp_path)
    _ok(machine.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    _lane_in_flight(sandbox, "ship")
    ender = threading.Timer(1.5, _end_lane, (sandbox, "ship"))
    ender.start()
    try:
        done = machine.cox("worker", "restart", "--unit", UNIT, "--when-idle", "--timeout", "60")
    finally:
        ender.join()
    assert done.returncode == 0, done.stdout + done.stderr
    steps = _steps(done.stdout)
    assert steps[0] == "drain" and steps[-2:] == ["restart", "activate"], done.stdout
    assert set(steps[1:-2]) == {"wait"} and f"wait {HOST}: 1 claim left" in done.stdout, done.stdout
    assert done.stdout.splitlines()[-3] == f"wait {HOST}: no claims left", done.stdout
    ran = record.read_text(encoding="utf-8").splitlines()
    assert len(ran) == 1 and UNIT in ran[0], f"the service manager ran once, on the named unit, after the lane ended: {ran}"
    assert _rows(sandbox)[HOST]["state"] == "active"


def test_restart_with_no_unit_restarts_the_unit_that_worker_service_writes(sandbox, tmp_path):
    machine, record = _stand_in(sandbox, tmp_path)
    _ok(machine.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    _lane_in_flight(sandbox, "ship")
    ender = threading.Timer(1.5, _end_lane, (sandbox, "ship"))
    ender.start()
    try:
        done = machine.cox("worker", "restart", "--when-idle", "--timeout", "60")
    finally:
        ender.join()
    assert done.returncode == 0, done.stdout + done.stderr
    steps = _steps(done.stdout)
    assert steps[0] == "drain" and steps[-2:] == ["restart", "activate"] and "wait" in steps, done.stdout
    ran = record.read_text(encoding="utf-8").splitlines()
    assert len(ran) == 1, ran
    assert ran[0] in ("systemctl --user restart coxswain-worker.service", f"launchctl kickstart -k gui/{os.getuid()}/coxswain-worker"), ran
    assert _rows(sandbox)[HOST]["state"] == "active"


def test_restart_times_out_on_a_lane_that_never_ends_and_leaves_the_host_active_without_a_restart(sandbox, tmp_path):
    machine, record = _stand_in(sandbox, tmp_path)
    _ok(machine.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    _lane_in_flight(sandbox, "stuck")
    done = machine.cox("worker", "restart", "--unit", UNIT, "--when-idle", "--timeout", "1")
    assert done.returncode == 1, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert lines[0].startswith("drain ") and lines[-2].startswith(f"timeout {HOST}: 1 claim still held"), done.stdout
    assert lines[-1] == f"activate {HOST}: active again", done.stdout
    assert "restart" not in _steps(done.stdout)
    assert not record.exists(), "no restart was run"
    assert _rows(sandbox)[HOST]["state"] == "active"


def test_restart_without_when_idle_refuses_and_leaves_the_host_row_alone(sandbox, tmp_path):
    machine, record = _stand_in(sandbox, tmp_path)
    _ok(machine.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    before = _rows(sandbox)[HOST]
    done = machine.cox("worker", "restart", "--unit", UNIT)
    assert done.returncode == 1 and "--when-idle" in done.stdout, done.stdout + done.stderr
    assert not record.exists()
    assert _rows(sandbox)[HOST] == before


def test_restart_that_fails_leaves_the_host_active_and_exits_one(sandbox, tmp_path):
    machine, record = _stand_in(sandbox, tmp_path, exit_code=3)
    _ok(machine.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    done = machine.cox("worker", "restart", "--unit", UNIT, "--when-idle", "--timeout", "10")
    assert done.returncode == 1, done.stdout + done.stderr
    assert f"restart {HOST}: failed with exit 3" in done.stdout, done.stdout
    assert done.stdout.splitlines()[-1] == f"activate {HOST}: active again", done.stdout
    assert len(record.read_text(encoding="utf-8").splitlines()) == 1
    assert _rows(sandbox)[HOST]["state"] == "active"


def test_a_lease_with_no_run_row_yet_holds_the_restart_until_it_ends(sandbox, tmp_path):
    machine, record = _stand_in(sandbox, tmp_path)
    _ok(machine.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    _sql(
        sandbox.store_url,
        "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES (%s, 'lane', 1, '2026-12-01T00:00:00Z', %s)",
        "runs:fresh", LATER,
    )
    ender = threading.Timer(1.5, _end_lane, (sandbox, "fresh"))
    ender.start()
    try:
        done = machine.cox("worker", "restart", "--unit", UNIT, "--when-idle", "--timeout", "60")
    finally:
        ender.join()
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"wait {HOST}: 1 claim left" in done.stdout, done.stdout
    assert done.stdout.splitlines()[-3] == f"wait {HOST}: no claims left", done.stdout
    assert len(record.read_text(encoding="utf-8").splitlines()) == 1


def test_a_sigterm_during_the_wait_activates_the_host_again_and_restarts_nothing(sandbox, tmp_path):
    machine, record = _stand_in(sandbox, tmp_path)
    _ok(machine.cox("host", "add", HOST, "--ssh", f"{HOST}.invalid", "--capacity", "2"))
    _lane_in_flight(sandbox, "held")
    log = tmp_path / "restart.out"
    with log.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(
            [str(machine.install.cox), "worker", "restart", "--unit", UNIT, "--when-idle", "--timeout", "120"],
            env={**machine.env, "PYTHONUNBUFFERED": "1"}, cwd=machine.home, text=True, stdout=out, stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 60
        while f"wait {HOST}: 1 claim left" not in log.read_text(encoding="utf-8"):
            assert proc.poll() is None and time.monotonic() < deadline, log.read_text(encoding="utf-8")
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
    said = log.read_text(encoding="utf-8")
    assert code != 0, said
    assert f"interrupted {HOST}: activating again" in said and f"activate {HOST}: active again" in said, said
    assert "restart" not in _steps(said)
    assert not record.exists(), "no restart was run"
    assert _rows(sandbox)[HOST]["state"] == "active"
