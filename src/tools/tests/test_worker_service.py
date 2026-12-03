"""The worker service installer's pure text: paths, the run argument list, the systemd unit and the launchd agent."""

from __future__ import annotations

import argparse
import plistlib
import sys
from pathlib import Path, PurePosixPath

import pytest

from agent_tools import chair_queue_units, worker_service

HOME = PurePosixPath("/srv/hub")
COX = "/opt/cox/bin/cox"
PROFILE = "/srv/cfg/profile.yaml"
ENV_FILE = "/srv/cfg/garage.env"
TMPDIR = "/var/tmp/coxswain-ops"
PATH = "/opt/cox/bin:/usr/bin"


def test_paths_sit_under_the_home():
    assert worker_service.unit_path(HOME) == PurePosixPath("/srv/hub/.config/systemd/user/coxswain-worker.service")
    assert worker_service.plist_path(HOME) == PurePosixPath("/srv/hub/Library/LaunchAgents/coxswain-worker.plist")
    assert worker_service.service_file("freebsd", HOME) is None


def test_the_linux_unit_carries_the_run_command_environment_tmpdir_and_stop_timeout():
    arguments = worker_service.run_arguments(COX, PROFILE, None, None, None)
    text = worker_service.unit_text(arguments, "/srv/ws", PATH, ENV_FILE, TMPDIR)
    lines = text.splitlines()
    assert f"ExecStart={COX} worker run --profile {PROFILE}" in lines
    assert f"EnvironmentFile=-{ENV_FILE}" in lines
    assert f"Environment=PATH={PATH}" in lines
    assert any(line.startswith("Environment=TMPDIR=") and TMPDIR in line for line in lines)
    assert "Restart=on-failure" in lines
    assert "RestartSec=30" in lines
    assert "TimeoutStopSec=300" in lines
    assert lines[-1] == "WantedBy=default.target"


def test_the_linux_unit_without_an_environment_file_or_tmpdir_writes_neither():
    text = worker_service.unit_text(worker_service.run_arguments(COX, PROFILE, None, None, None), "/srv/ws", None, None, None)
    assert "EnvironmentFile" not in text
    assert "TMPDIR" not in text
    assert "Environment=PATH" not in text


def test_the_plist_names_its_label_arguments_keepalive_and_escapes_values():
    arguments = worker_service.run_arguments(COX, PROFILE, 2, "a&b", ["os:<mac>"])
    text = worker_service.plist_text(arguments, "/srv/ws&co", PATH, None, TMPDIR)
    agent = plistlib.loads(text.encode("utf-8"))
    assert agent["Label"] == "coxswain-worker"
    assert agent["ProgramArguments"] == [
        COX, "worker", "run", "--profile", PROFILE, "--lanes", "2", "--name", "a&b", "--capability", "os:<mac>"]
    assert agent["KeepAlive"] is True
    assert agent["WorkingDirectory"] == "/srv/ws&co"
    assert agent["EnvironmentVariables"] == {"PATH": PATH, "TMPDIR": TMPDIR}
    assert "a&amp;b" in text and "os:&lt;mac&gt;" in text


def test_the_plist_sources_the_environment_file_before_the_run_command():
    arguments = worker_service.run_arguments(COX, PROFILE, None, None, None)
    agent = plistlib.loads(worker_service.plist_text(arguments, "/srv/ws", PATH, ENV_FILE, None).encode("utf-8"))
    assert agent["ProgramArguments"][0] == "/bin/sh"
    assert agent["ProgramArguments"][4:] == [ENV_FILE, COX, "worker", "run", "--profile", PROFILE]
    assert "TMPDIR" not in agent["EnvironmentVariables"]


def test_no_optional_flag_reaches_the_arguments_when_none_is_given():
    assert worker_service.run_arguments(COX, PROFILE, None, None, None) == [COX, "worker", "run", "--profile", PROFILE]
    assert worker_service.run_arguments(COX, PROFILE, None, None, []) == [COX, "worker", "run", "--profile", PROFILE]


def test_lanes_name_and_capabilities_reach_the_arguments_in_a_fixed_order():
    assert worker_service.run_arguments(COX, PROFILE, 3, "host-a", ["os:macos", "toolchain:go"]) == [
        COX, "worker", "run", "--profile", PROFILE, "--lanes", "3", "--name", "host-a",
        "--capability", "os:macos", "--capability", "toolchain:go"]


def test_the_plist_shares_the_chair_queue_agent_shape_and_adds_only_the_stop_and_throttle_keys():
    inputs = chair_queue_units.UnitInputs(COX, "/srv/ws", "chair", PROFILE, PATH, None, TMPDIR)
    chair = plistlib.loads(chair_queue_units.plist_text(inputs, "launch").encode("utf-8"))
    arguments = worker_service.run_arguments(COX, PROFILE, None, None, None)
    worker = plistlib.loads(worker_service.plist_text(arguments, "/srv/ws", PATH, None, TMPDIR).encode("utf-8"))
    shared = ("RunAtLoad", "KeepAlive", "WorkingDirectory", "EnvironmentVariables")
    assert {key: worker[key] for key in shared} == {key: chair[key] for key in shared}
    assert set(worker) - set(chair) == {"ExitTimeOut", "ThrottleInterval"}
    assert (worker["ExitTimeOut"], worker["ThrottleInterval"]) == (300, 30)


def test_a_name_or_capability_systemd_would_split_is_refused_by_its_flag():
    assert worker_service.unsafe_refusal("a b", None).startswith("worker service: systemd would split or expand --name;")
    assert worker_service.unsafe_refusal(None, ["os:macos", "x%y"]).startswith(
        "worker service: systemd would split or expand --capability 2;")


def test_safe_or_absent_name_and_capabilities_are_not_refused():
    assert worker_service.unsafe_refusal("host-a", ["os:macos", "toolchain:go"]) is None
    assert worker_service.unsafe_refusal(None, None) is None


def test_each_supported_platform_has_its_own_service_file_and_others_have_none():
    assert worker_service.service_file("linux", HOME) == worker_service.unit_path(HOME)
    assert worker_service.service_file("darwin", HOME) == worker_service.plist_path(HOME)
    assert worker_service.service_file("win32", HOME) is None


def test_the_lines_to_run_name_the_manager_and_the_file():
    linux = worker_service.enable_lines("linux", worker_service.unit_path(HOME), 501)
    assert linux == ["systemctl --user daemon-reload", "systemctl --user enable --now coxswain-worker.service"]
    mac = worker_service.enable_lines("darwin", worker_service.plist_path(HOME), 501)
    assert mac == ["launchctl bootstrap gui/501 /srv/hub/Library/LaunchAgents/coxswain-worker.plist"]


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="the worker service is systemd or launchd only")
def test_install_without_cox_on_path_refuses_in_the_workers_own_words(tmp_path: Path, monkeypatch, capsys):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(empty))
    args = argparse.Namespace(install=True, name=None, capability=[], lanes=None, environment_file=None, profile=None)
    assert worker_service.cmd_service(args) == 2
    assert capsys.readouterr().out == "worker service: cox is not on PATH\n"
    assert not any(tmp_path.rglob("coxswain-worker.*"))
