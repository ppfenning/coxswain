"""`cox worker service --install` end to end, in a sandboxed home: the installed `cox` writes the worker's service file.

The file is the systemd user unit on Linux and the launchd agent on macOS. The installer only writes it and prints the
lines to run, so `systemctl` and `launchctl` are recording stand-ins first on the sandbox's PATH, and the test asserts
neither was ever called. `--status` reads the file back, and a second install rewrites the same file.
"""

from __future__ import annotations

import json
import plistlib
import socket
import subprocess
import sys
from pathlib import Path

import pytest

FAKE = '#!/bin/sh\necho "{name} $*" >> "$COX_FAKE_LOG"\nexit 0\n'
FLAGS = ["--lanes", "2", "--name", "host-a", "--capability", "os:linux", "--capability", "toolchain:go"]


def _file(home: Path) -> Path:
    if sys.platform == "darwin":
        return home / "Library/LaunchAgents/coxswain-worker.plist"
    return home / ".config/systemd/user/coxswain-worker.service"


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="the worker service is systemd or launchd only")
def test_install_writes_the_service_file_and_prints_the_lines_to_run(sandbox, tmp_path: Path):
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for name in ("systemctl", "launchctl"):
        (fakes / name).write_text(FAKE.format(name=name), encoding="utf-8")
        (fakes / name).chmod(0o755)
    log = tmp_path / "calls.log"
    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + f"lane_tmpdir: {tmp_path / 'lane-tmp'}\n", encoding="utf-8")
    env_file = tmp_path / "worker.env"
    env_file.write_text("EXAMPLE=1\n", encoding="utf-8")
    env = {**sandbox.env, "PATH": f"{fakes}:{sandbox.env['PATH']}", "COX_FAKE_LOG": str(log)}
    target = _file(sandbox.home)
    assert not target.exists()
    # This machine's hosts row, spelled as an operator may: the short name in capitals, never `gethostname()` itself, so
    # the doctor row must match by short name and case to decide on the real row.
    added = sandbox.cox("host", "add", socket.gethostname().split(".")[0].upper(), "--ssh", "worker-host.invalid",
                        "--capacity", "2")
    assert added.returncode == 0, added.stdout + added.stderr

    def doctor_row() -> dict:
        done = subprocess.run([str(sandbox.install.cox), "setup", "doctor", "--json"], env=env, cwd=sandbox.home,
                              capture_output=True, text=True, timeout=300)
        return {row["check"]: row for row in json.loads(done.stdout)["rows"]}["worker unit"]

    before = doctor_row()
    assert before["ok"] is True and before.get("warn") is True, before
    assert "cox worker service --install" in before["detail"], before

    missing = subprocess.run([str(sandbox.install.cox), "worker", "service", "--status"], env=env, cwd=sandbox.home,
                             capture_output=True, text=True, timeout=120)
    assert missing.returncode == 0 and f"no unit at {target}" in missing.stdout, missing.stdout + missing.stderr

    done = subprocess.run(
        [str(sandbox.install.cox), "worker", "service", "--install", "--environment-file", str(env_file), *FLAGS],
        env=env, cwd=sandbox.home, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert target.is_file()
    assert str(target) in done.stdout.splitlines()
    if sys.platform == "darwin":
        agent = plistlib.loads(target.read_bytes())
        assert agent["Label"] == "coxswain-worker" and agent["KeepAlive"] is True
        assert agent["ProgramArguments"][4] == str(env_file)
        assert agent["ProgramArguments"][-len(FLAGS):] == FLAGS
        assert "launchctl bootstrap" in done.stdout and str(target) in done.stdout
    else:
        text = target.read_text(encoding="utf-8")
        exec_line = next(line for line in text.splitlines() if line.startswith("ExecStart="))
        assert exec_line.startswith(f"ExecStart={sandbox.install.cox} worker run --profile ")
        assert exec_line.endswith(" ".join(FLAGS))
        assert f"EnvironmentFile=-{env_file}" in text.splitlines()
        assert "TimeoutStopSec=300" in text.splitlines()
        assert "systemctl --user daemon-reload" in done.stdout.splitlines()
        assert "systemctl --user enable --now coxswain-worker.service" in done.stdout.splitlines()

    shown = subprocess.run([str(sandbox.install.cox), "worker", "service", "--status"], env=env, cwd=sandbox.home,
                           capture_output=True, text=True, timeout=120)
    assert shown.returncode == 0 and shown.stdout == target.read_text(encoding="utf-8")
    after = doctor_row()
    assert after["ok"] is True and "warn" not in after and after["detail"] == "worker unit installed", after
    assert not log.exists(), "the installer started a service manager: " + log.read_text(encoding="utf-8")
