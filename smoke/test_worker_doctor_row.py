"""`cox setup doctor` and the `worker unit` row, in a sandboxed home.

An active hosts row with capacity and no worker unit file warns, and the warning leaves the exit code and the overall
verdict as they were; a unit file at the platform's path turns the row ok. The file is written directly, not installed.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest


def _unit_file(home: Path) -> Path:
    if sys.platform == "darwin":
        return home / "Library/LaunchAgents/coxswain-worker.plist"
    return home / ".config/systemd/user/coxswain-worker.service"


def _doctor(sandbox) -> tuple[int, dict]:
    done = subprocess.run([str(sandbox.install.cox), "setup", "doctor", "--json"], env=sandbox.env, cwd=sandbox.home,
                          capture_output=True, text=True, timeout=300)
    return done.returncode, json.loads(done.stdout)


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="the worker service is systemd or launchd only")
def test_doctor_warns_on_an_active_host_with_capacity_and_no_unit_then_is_ok_once_the_unit_exists(sandbox):
    added = sandbox.cox("host", "add", socket.gethostname(), "--ssh", "worker-host.invalid", "--capacity", "2")
    assert added.returncode == 0, added.stdout + added.stderr
    target = _unit_file(sandbox.home)
    assert not target.exists()

    code_before, before = _doctor(sandbox)
    row = {r["check"]: r for r in before["rows"]}["worker unit"]
    assert row["ok"] is True and row.get("warn") is True, row
    assert "cox worker service --install" in row["detail"], row
    others_before = [r for r in before["rows"] if r["check"] != "worker unit"]

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("[Service]\n", encoding="utf-8")

    code_after, after = _doctor(sandbox)
    row = {r["check"]: r for r in after["rows"]}["worker unit"]
    assert row["ok"] is True and "warn" not in row and row["detail"] == "worker unit installed", row
    assert [r for r in after["rows"] if r["check"] != "worker unit"] == others_before
    assert code_before == code_after and before["ok"] == after["ok"]
