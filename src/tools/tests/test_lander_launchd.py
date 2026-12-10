"""The lander's launchd agent text and paths: pure functions, literal inputs."""

from __future__ import annotations

import plistlib

import pytest

from agent_tools import lander_cli, route


def _plist(**overrides) -> dict:
    args = {"cox": "/opt/cox", "workspace_dir": "/srv/ws", "interval": 30, "profile": "/srv/p.yaml", "path": "/a:/b"}
    return plistlib.loads(lander_cli.plist_text(**{**args, **overrides}).encode("utf-8"))


def test_the_agent_runs_the_lander_loop_and_stays_up():
    parsed = _plist()
    assert parsed["Label"] == "coxswain-lander"
    assert parsed["ProgramArguments"] == ["/opt/cox", "lander", "run", "--interval", "30", "--profile", "/srv/p.yaml"]
    assert parsed["RunAtLoad"] is True
    assert parsed["KeepAlive"] is True
    assert (parsed["ExitTimeOut"], parsed["ThrottleInterval"]) == (300, 30)
    assert parsed["WorkingDirectory"] == "/srv/ws"
    assert parsed["EnvironmentVariables"] == {"PATH": "/a:/b"}


def test_tmpdir_is_set_only_when_given():
    assert _plist(tmpdir="/srv/lane")["EnvironmentVariables"] == {"PATH": "/a:/b", "TMPDIR": "/srv/lane"}


def test_an_environment_file_is_sourced_at_launch_not_copied():
    parsed = _plist(environment_file="/srv/garage.env")
    assert parsed["ProgramArguments"][:2] == ["/bin/sh", "-c"]
    assert "/srv/garage.env" in parsed["ProgramArguments"]
    assert "/srv/garage.env" not in str(parsed["EnvironmentVariables"])
    assert parsed["ProgramArguments"][-7:] == ["/opt/cox", "lander", "run", "--interval", "30", "--profile", "/srv/p.yaml"]


def test_the_upgrade_restarts_the_loaded_agent_in_place():
    assert lander_cli.kickstart_argv(501) == ["launchctl", "kickstart", "-k", "gui/501/coxswain-lander"]


def test_the_platform_falls_back_to_linux():
    assert lander_cli.service_platform(None, "freebsd") == "linux"
    assert lander_cli.service_platform("linux", "darwin") == "linux"


def test_the_profile_names_the_platform_the_install_doctor_and_upgrade_use():
    assert lander_cli.profile_platform({"service_platform": "darwin"}) == "darwin"
    assert lander_cli.profile_platform({"service_platform": "linux"}) == "linux"
    assert lander_cli.profile_platform({"service_platform": "plan9"}) is None
    assert lander_cli.profile_platform({}) is None
    assert lander_cli.profile_platform(None) is None
    assert lander_cli.service_platform(lander_cli.profile_platform({"service_platform": "darwin"}), "linux") == "darwin"


def test_the_profile_keeps_service_platform_lower_case_and_refuses_any_other_value():
    assert route.parse_profile("service_platform: Darwin\n")["service_platform"] == "darwin"
    assert route.parse_profile("service_platform: 'linux'\n")["service_platform"] == "linux"
    with pytest.raises(route.ProfileError, match="service_platform is one of linux, darwin"):
        route.parse_profile("service_platform: windows\n")
