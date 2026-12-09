"""The lander's launchd agent text and paths: pure functions, literal inputs."""

from __future__ import annotations

import plistlib
from pathlib import Path

from agent_tools import lander_cli

HOME = Path("/srv/u")


def _plist(**overrides) -> dict:
    args = {"cox": "/opt/cox", "workspace_dir": "/srv/ws", "interval": 30, "profile": "/srv/p.yaml", "path": "/a:/b"}
    return plistlib.loads(lander_cli.lander_plist_text(**{**args, **overrides}).encode("utf-8"))


def test_the_agent_runs_the_lander_loop_and_stays_up():
    parsed = _plist()
    assert parsed["Label"] == "coxswain-lander"
    assert parsed["ProgramArguments"] == ["/opt/cox", "lander", "run", "--interval", "30", "--profile", "/srv/p.yaml"]
    assert parsed["RunAtLoad"] is True
    assert parsed["KeepAlive"] is True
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


def test_every_interpolated_value_is_xml_escaped():
    text = lander_cli.lander_plist_text("/o&x", "/w<s", 5, "/p>q", "/a&b", None, "/t<d")
    assert "/o&amp;x" in text and "/w&lt;s" in text and "/p&gt;q" in text and "/a&amp;b" in text and "/t&lt;d" in text
    assert plistlib.loads(text.encode("utf-8"))["WorkingDirectory"] == "/w<s"


def test_the_paths_and_the_platform():
    assert lander_cli.plist_path(HOME) == HOME / "Library/LaunchAgents/coxswain-lander.plist"
    assert lander_cli.service_path("linux", HOME) == HOME / ".config/systemd/user/coxswain-lander.service"
    assert lander_cli.service_path("darwin", HOME) == lander_cli.plist_path(HOME)
    assert lander_cli.service_platform(None, "darwin") == "darwin"
    assert lander_cli.service_platform(None, "freebsd") == "linux"
    assert lander_cli.service_platform("linux", "darwin") == "linux"
    assert lander_cli.launchctl_lines(HOME / "a.plist") == ["launchctl bootstrap gui/$(id -u) /srv/u/a.plist"]
