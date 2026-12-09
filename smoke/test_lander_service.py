"""`cox lander service` with `--platform darwin`, end to end in a sandboxed home: install, status, uninstall.

The installed `cox` writes the launchd agent under the sandbox home's Library/LaunchAgents and prints the bootstrap
line; it runs no launchd tool. The file is read back with plistlib, and `plutil -lint` checks it where it exists.
`--platform linux` still writes the systemd unit.
"""

from __future__ import annotations

import plistlib
import shutil
import subprocess
from pathlib import Path


def _cox(sandbox, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(sandbox.install.cox), "lander", "service", *args], env=sandbox.env, cwd=sandbox.home,
                          capture_output=True, text=True, timeout=120)


def _agent(sandbox) -> Path:
    return sandbox.home / "Library/LaunchAgents/coxswain-lander.plist"


def test_install_status_and_uninstall_of_the_launchd_agent(sandbox):
    agent = _agent(sandbox)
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

    gone = _cox(sandbox, "--platform", "darwin", "--uninstall")
    assert gone.returncode == 0 and f"removed {agent}" in gone.stdout and not agent.exists()
    again = _cox(sandbox, "--platform", "darwin", "--uninstall")
    assert again.returncode == 0 and "nothing to remove" in again.stdout


def test_a_linux_install_still_writes_the_systemd_unit(sandbox):
    done = _cox(sandbox, "--platform", "linux", "--install")
    assert done.returncode == 0, done.stdout + done.stderr
    unit = sandbox.home / ".config/systemd/user/coxswain-lander.service"
    assert "ExecStart=" in unit.read_text(encoding="utf-8")
    assert "systemctl --user enable --now coxswain-lander.service" in done.stdout
    assert not _agent(sandbox).exists()
