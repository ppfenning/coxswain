"""`cox lander service --platform darwin --install` finds Docker Desktop on PATH when absent from the caller PATH."""

from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path

from agent_tools import docker_path


def _path_without_docker(path: str) -> str:
    entries = []
    for entry in path.split(os.pathsep):
        if not entry:
            continue
        candidate = Path(entry) / "docker"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            continue
        entries.append(entry)
    return os.pathsep.join(entries)


def _write_executable(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)


def test_darwin_install_appends_home_docker_bin_unless_docker_is_already_on_path(sandbox, tmp_path: Path):
    home_docker_bin = sandbox.home / ".docker/bin"
    _write_executable(home_docker_bin / "docker")
    docker_free_path = _path_without_docker(sandbox.env["PATH"])

    done = subprocess.run(
        [str(sandbox.install.cox), "lander", "service", "--platform", "darwin", "--install"],
        env={**sandbox.env, "PATH": docker_free_path},
        cwd=sandbox.home,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr

    agent = sandbox.home / "Library/LaunchAgents/coxswain-lander.plist"
    parsed = plistlib.loads(agent.read_bytes())
    entries = parsed["EnvironmentVariables"]["PATH"].split(":")
    app_docker = Path(docker_path.DOCKER_APP_BIN) / "docker"
    expected_tail = docker_path.DOCKER_APP_BIN if app_docker.is_file() and os.access(app_docker, os.X_OK) else str(home_docker_bin)
    assert entries[-1] == expected_tail

    on_path_bin = tmp_path / "on-path-bin"
    _write_executable(on_path_bin / "docker")
    again = subprocess.run(
        [str(sandbox.install.cox), "lander", "service", "--platform", "darwin", "--install"],
        env={**sandbox.env, "PATH": f"{docker_free_path}:{on_path_bin}"},
        cwd=sandbox.home,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert again.returncode == 0, again.stdout + again.stderr
    entries_again = plistlib.loads(agent.read_bytes())["EnvironmentVariables"]["PATH"].split(":")
    assert str(home_docker_bin) not in entries_again
    assert str(on_path_bin) in entries_again

    linux = subprocess.run(
        [str(sandbox.install.cox), "lander", "service", "--platform", "linux", "--install"],
        env={**sandbox.env, "PATH": docker_free_path},
        cwd=sandbox.home,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert linux.returncode == 0, linux.stdout + linux.stderr
    unit_text = (sandbox.home / ".config/systemd/user/coxswain-lander.service").read_text(encoding="utf-8")
    assert str(home_docker_bin) not in unit_text
