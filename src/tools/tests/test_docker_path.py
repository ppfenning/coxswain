"""Docker Desktop macOS CLI directory resolution: pure rules and thin disk probe."""

from __future__ import annotations

import plistlib
from pathlib import Path

from agent_tools import docker_path, setup_install


def test_app_bundle_wins_over_home_docker_bin_on_darwin():
    home = "/srv/u"
    home_bin = f"{home}/.docker/bin"
    assert docker_path.extra_dir(
        "darwin", home, "/usr/bin:/bin", {docker_path.DOCKER_APP_BIN, home_bin},
    ) == docker_path.DOCKER_APP_BIN
    assert docker_path.extra_dir("darwin", home, "/usr/bin:/bin", {home_bin}) == home_bin


def test_no_extra_dir_on_linux_when_docker_on_path_or_when_absent():
    home = "/srv/u"
    home_bin = f"{home}/.docker/bin"
    assert docker_path.extra_dir("linux", home, "/usr/bin:/bin", {docker_path.DOCKER_APP_BIN, home_bin}) is None
    assert docker_path.extra_dir("darwin", home, "/usr/local/bin:/usr/bin", {"/usr/local/bin", home_bin}) is None
    assert docker_path.extra_dir("darwin", home, "/usr/bin:/bin", set()) is None
    assert docker_path.candidates("") == (docker_path.DOCKER_APP_BIN,)


def test_append_dir_adds_once_at_end_and_skips_duplicates():
    assert docker_path.append_dir("/a:/b", None) == "/a:/b"
    assert docker_path.append_dir("/a:/b", "/opt/docker/bin") == "/a:/b:/opt/docker/bin"
    assert docker_path.append_dir("/a:/opt/docker/bin:/b", "/opt/docker/bin") == "/a:/opt/docker/bin:/b"
    assert docker_path.append_dir("", "/opt/docker/bin") == "/opt/docker/bin"


def test_setup_install_chair_service_steps_appends_docker_dir_on_darwin_only():
    home = "/srv/u"
    home_bin = f"{home}/.docker/bin"
    darwin_steps = setup_install.chair_service_steps(
        "darwin", home, "/opt/bin/cox", "/ws", "/p.yaml", docker_dirs=(home_bin,),
    )
    write_darwin = next(s for s in darwin_steps if s["op"] == "write")
    parsed = plistlib.loads(write_darwin["text"].encode("utf-8"))
    assert parsed["EnvironmentVariables"]["PATH"].endswith(f":{home_bin}")

    linux_steps = setup_install.chair_service_steps(
        "linux", home, "/opt/bin/cox", "/ws", "/p.yaml", docker_dirs=(home_bin,),
    )
    write_linux = next(s for s in linux_steps if s["op"] == "write")
    assert home_bin not in write_linux["text"]


def test_path_with_docker_checks_executable_docker_on_disk(tmp_path: Path):
    home = tmp_path / "home"
    base_path = f"{tmp_path / 'empty-bin'}:{tmp_path / 'more-bin'}"
    docker_bin = home / ".docker/bin"
    docker_bin.mkdir(parents=True)
    binary = docker_bin / "docker"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o644)
    if Path(docker_path.DOCKER_APP_BIN, "docker").is_file():
        expected = f"{base_path}:{docker_path.DOCKER_APP_BIN}"
    else:
        assert docker_path.path_with_docker(base_path, "darwin", home) == base_path
        expected = f"{base_path}:{docker_bin}"

    binary.chmod(0o755)
    assert docker_path.path_with_docker(base_path, "darwin", home) == expected
    assert docker_path.path_with_docker(base_path, "linux", home) == base_path
    assert docker_path.path_with_docker(f"{base_path}:{docker_bin}", "darwin", home) == (
        f"{base_path}:{docker_bin}" if expected.endswith(str(docker_bin)) else f"{base_path}:{docker_bin}:{docker_path.DOCKER_APP_BIN}"
    )
