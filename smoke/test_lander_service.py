"""`cox lander service` with `--platform darwin`, end to end in a sandboxed home: install, status, uninstall.

The installed `cox` writes the launchd agent under the sandbox home's Library/LaunchAgents and prints the bootstrap
line; it runs no launchd tool. The file is read back with plistlib, and `plutil -lint` checks it where it exists.
`--platform linux` still writes the systemd unit. The profile's `service_platform` names the same platform, so the
real `cox setup doctor` reads the file the install wrote for its `lander unit` row, on any host. On an edge machine
whose profile says darwin, `cox upgrade` restarts the loaded agent through a recording `launchctl` stand-in.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest

FAKE = '#!/bin/sh\necho "{name} $*" >> "$COX_FAKE_LOG"\nexit 0\n'
UPGRADE_TIMEOUT_S = 900


def _cox(sandbox, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(sandbox.install.cox), "lander", "service", *args], env=sandbox.env, cwd=sandbox.home,
                          capture_output=True, text=True, timeout=120)


def _agent(sandbox) -> Path:
    return sandbox.home / "Library/LaunchAgents/coxswain-lander.plist"


def _service_platform(home: Path, platform: str) -> None:
    profile = home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + f"service_platform: {platform}\n", encoding="utf-8")


def _lander_row(sandbox) -> dict:
    done = subprocess.run([str(sandbox.install.cox), "setup", "doctor", "--json"], env=sandbox.env, cwd=sandbox.home,
                          capture_output=True, text=True, timeout=300)
    return {row["check"]: row for row in json.loads(done.stdout)["rows"]}["lander unit"]


def test_install_status_and_uninstall_of_the_launchd_agent(sandbox):
    agent = _agent(sandbox)
    _service_platform(sandbox.home, "darwin")
    before = _lander_row(sandbox)
    assert before == {"check": "lander unit", "ok": True, "detail": "not installed"}
    assert "no unit at" in _cox(sandbox, "--platform", "darwin").stdout

    done = _cox(sandbox, "--platform", "darwin", "--install", "--interval", "45")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"launchctl bootstrap gui/$(id -u) {agent}" in done.stdout
    parsed = plistlib.loads(agent.read_bytes())
    assert parsed["Label"] == "coxswain-lander"
    assert " ".join(parsed["ProgramArguments"]).count(" lander run --interval 45 --profile ") == 1
    assert parsed["RunAtLoad"] is True and parsed["KeepAlive"] is True
    assert parsed["WorkingDirectory"] == str(sandbox.workspace)
    assert parsed["EnvironmentVariables"]["PATH"]
    assert parsed["ThrottleInterval"] == 30 and parsed["ExitTimeOut"] == 300
    assert agent.stat().st_mode & 0o777 == 0o644
    if shutil.which("plutil"):  # macOS only: launchd's own plist linter
        assert subprocess.run(["plutil", "-lint", str(agent)], capture_output=True, text=True).returncode == 0

    assert _cox(sandbox, "--platform", "darwin", "--status").stdout == agent.read_text(encoding="utf-8")
    assert _cox(sandbox, "--status").stdout == agent.read_text(encoding="utf-8")  # the profile's platform
    after = _lander_row(sandbox)
    assert after == {"check": "lander unit", "ok": True, "detail": "coxswain-lander.plist installed"}

    gone = _cox(sandbox, "--platform", "darwin", "--uninstall")
    assert gone.returncode == 0 and f"removed {agent}" in gone.stdout and not agent.exists()
    again = _cox(sandbox, "--platform", "darwin", "--uninstall")
    assert again.returncode == 0 and "nothing to remove" in again.stdout


def test_a_linux_install_still_writes_the_systemd_unit(sandbox):
    _service_platform(sandbox.home, "linux")
    assert _lander_row(sandbox) == {"check": "lander unit", "ok": True, "detail": "not installed"}
    done = _cox(sandbox, "--platform", "linux", "--install")
    assert done.returncode == 0, done.stdout + done.stderr
    unit = sandbox.home / ".config/systemd/user/coxswain-lander.service"
    assert "ExecStart=" in unit.read_text(encoding="utf-8")
    assert "systemctl --user enable --now coxswain-lander.service" in done.stdout
    assert not _agent(sandbox).exists()
    row = _lander_row(sandbox)
    assert row == {"check": "lander unit", "ok": True, "detail": "coxswain-lander.service installed"}

    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("service_platform: linux", "service_platform: darwin"),
                       encoding="utf-8")
    mismatch = _lander_row(sandbox)
    assert mismatch["ok"] is False
    assert "coxswain-lander.service" in mismatch["detail"]
    assert "cox lander service --install" in mismatch["detail"]


@pytest.mark.forge
def test_an_edge_upgrade_restarts_the_loaded_launchd_agent(edge_machine, tmp_path: Path):
    # The profile says darwin, so the upgrade looks for the agent the darwin install wrote and asks launchctl, here a
    # recording stand-in first on PATH that says the agent is loaded, to restart it in place.
    sandbox = edge_machine.sandbox
    _service_platform(sandbox.home, "darwin")
    cox = str(sandbox.home / ".local" / "bin" / "cox")
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    (fakes / "launchctl").write_text(FAKE.format(name="launchctl"), encoding="utf-8")
    (fakes / "launchctl").chmod(0o755)
    log = tmp_path / "calls.log"
    env = {**sandbox.env, "PATH": f"{fakes}:{sandbox.env['PATH']}", "COX_FAKE_LOG": str(log)}
    installed = subprocess.run([cox, "lander", "service", "--install"], env=env, cwd=sandbox.home,
                               capture_output=True, text=True, timeout=120)
    assert installed.returncode == 0 and _agent(sandbox).is_file(), installed.stdout + installed.stderr
    assert not log.exists(), "the installer ran launchctl: " + log.read_text(encoding="utf-8")

    done = subprocess.run([cox, "upgrade"], env=env, cwd=sandbox.home, capture_output=True, text=True,
                          timeout=UPGRADE_TIMEOUT_S)

    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    assert f"edge: upgraded {edge_machine.origin.base[:12]} -> {edge_machine.origin.newer[:12]}" in output
    target = f"gui/{os.getuid()}/coxswain-lander"
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"launchctl print {target}",
        f"launchctl print {target}",
        f"launchctl kickstart -k {target}",
        f"launchctl print {target}",
    ]
