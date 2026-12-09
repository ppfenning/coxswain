from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from agent_tools import chair_restart, chair_service, cli


def test_unit_text_with_an_environment_file_loads_it_and_runs_the_labelled_chair() -> None:
    text = chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, "/home/user/.config/agent-tools/garage.env")
    assert "EnvironmentFile=-/home/user/.config/agent-tools/garage.env" in text
    assert "ExecStart=/usr/local/bin/cox chair run --label chair --interval 60" in text


def test_unit_text_without_an_environment_file_has_no_such_line() -> None:
    assert "EnvironmentFile" not in chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, None)


def test_unit_text_names_the_restart_exit_code_beside_restart_on_failure() -> None:
    texts = [
        chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, "/h/garage.env"),
        chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, None),
        chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, "/h/garage.env", profile="/p.yaml"),
    ]
    for text in texts:
        lines = text.splitlines()
        assert f"RestartForceExitStatus={chair_restart.RESTART_EXIT_CODE}" in lines
        assert "Restart=on-failure" in lines
        assert "RestartSec=30" in lines


def test_path_value_orders_cox_dir_then_venv_bins_then_the_default() -> None:
    assert chair_service.path_value("/home/user/.local/bin/cox", "/t/.venv/bin", "/g/.venv/bin", "/usr/local/bin:/usr/bin") == (
        "/home/user/.local/bin:/t/.venv/bin:/g/.venv/bin:/usr/local/bin:/usr/bin"
    )


def test_path_value_drops_an_empty_venv_entry_and_keeps_the_first_duplicate() -> None:
    assert chair_service.path_value("/usr/bin/cox", "/t/.venv/bin", "", "/usr/local/bin::/usr/bin:/t/.venv/bin") == (
        "/usr/bin:/t/.venv/bin:/usr/local/bin"
    )


def test_path_with_docker_appends_the_first_missing_docker_dir_on_darwin_only() -> None:
    dirs = ["/usr/local/bin", "/opt/docker/bin"]
    assert chair_service.path_with_docker("/a:/b", "darwin", dirs) == "/a:/b:/usr/local/bin"
    assert chair_service.path_with_docker("/a:/usr/local/bin", "darwin", dirs) == "/a:/usr/local/bin:/opt/docker/bin"
    assert chair_service.path_with_docker("/a:/usr/local/bin", "darwin", dirs[:1]) == "/a:/usr/local/bin"
    assert chair_service.path_with_docker("/a:/b", "darwin", []) == "/a:/b"
    assert chair_service.path_with_docker("/a:/b", "linux", dirs) == "/a:/b"


def test_unit_text_renders_one_path_line_only_when_given_a_path() -> None:
    with_path = chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, None, path="/a:/b")
    assert with_path.splitlines().count("Environment=PATH=/a:/b") == 1
    assert "Environment=" not in chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, None)


def test_watchdog_names_are_the_files_and_label_the_edge_reuses() -> None:
    assert chair_service.WATCHDOG_SERVICE_NAME == "coxswain-chair-watchdog.service"
    assert chair_service.WATCHDOG_TIMER_NAME == "coxswain-chair-watchdog.timer"
    assert chair_service.WATCHDOG_PLIST_LABEL == "coxswain-chair-watchdog"
    assert chair_service.WATCHDOG_PLIST_NAME == "coxswain-chair-watchdog.plist"


def test_watchdog_service_text_runs_the_oneshot_watchdog_with_the_profile() -> None:
    lines = chair_service.watchdog_service_text("/usr/local/bin/cox", "/p.yaml", "/a:/b", "/h/garage.env").splitlines()
    assert "Type=oneshot" in lines
    assert "ExecStart=/usr/local/bin/cox chair watchdog --profile /p.yaml" in lines
    assert "Environment=PATH=/a:/b" in lines
    assert "EnvironmentFile=-/h/garage.env" in lines


def test_watchdog_service_text_without_an_environment_file_has_no_such_line() -> None:
    assert "EnvironmentFile" not in chair_service.watchdog_service_text("/usr/local/bin/cox", "/p.yaml", "/a:/b", None)


def test_watchdog_timer_text_uses_the_given_minutes() -> None:
    lines = chair_service.watchdog_timer_text(7).splitlines()
    assert "OnBootSec=7min" in lines
    assert "OnUnitActiveSec=7min" in lines
    assert lines.index("[Timer]") < lines.index("Unit=coxswain-chair-watchdog.service") < lines.index("[Install]")
    assert lines.index("[Install]") < lines.index("WantedBy=timers.target")


def test_watchdog_plist_text_carries_label_arguments_interval_and_path() -> None:
    parsed = plistlib.loads(chair_service.watchdog_plist_text("/usr/local/bin/cox", "/p.yaml", "/a:/b", 7).encode())
    assert parsed == {
        "Label": "coxswain-chair-watchdog",
        "ProgramArguments": ["/usr/local/bin/cox", "chair", "watchdog", "--profile", "/p.yaml"],
        "StartInterval": 420,
        "EnvironmentVariables": {"PATH": "/a:/b"},
    }


def test_watchdog_plist_text_escapes_xml_special_characters() -> None:
    text = chair_service.watchdog_plist_text("/bin/cox", "/p.yaml", "/a&b:/c<d", 5)
    assert "<string>/a&amp;b:/c&lt;d</string>" in text
    assert plistlib.loads(text.encode())["EnvironmentVariables"] == {"PATH": "/a&b:/c<d"}


def test_chair_plist_text_runs_at_load_and_keeps_the_chair_alive() -> None:
    text = chair_service.chair_plist_text("/usr/local/bin/cox", "/ws", "chair", 60, "/a:/b", "/p.yaml")
    assert "<key>RunAtLoad</key>\n  <true/>" in text
    assert "<key>KeepAlive</key>\n  <true/>" in text
    assert plistlib.loads(text.encode()) == {
        "Label": "coxswain-chair",
        "ProgramArguments": [
            "/usr/local/bin/cox", "chair", "run", "--label", "chair", "--interval", "60", "--profile", "/p.yaml",
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "WorkingDirectory": "/ws",
        "EnvironmentVariables": {"PATH": "/a:/b"},
    }


def test_chair_plist_text_escapes_xml_special_characters() -> None:
    text = chair_service.chair_plist_text("/bin/cox", "/w&s", "a<b", 5, "/a&b:/c<d", "/p.yaml")
    assert "<string>/a&amp;b:/c&lt;d</string>" in text
    parsed = plistlib.loads(text.encode())
    assert (parsed["WorkingDirectory"], parsed["EnvironmentVariables"]) == ("/w&s", {"PATH": "/a&b:/c<d"})
    assert "a<b" in parsed["ProgramArguments"]


def test_chair_plist_names_and_path_are_the_launch_agents_file() -> None:
    assert chair_service.CHAIR_PLIST_LABEL == "coxswain-chair"
    assert chair_service.CHAIR_PLIST_NAME == "coxswain-chair.plist"
    assert chair_service.chair_plist_path(Path("/home/user")) == Path("/home/user/Library/LaunchAgents/coxswain-chair.plist")


def test_unit_args_round_trips_unit_text() -> None:
    full = chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, "/h/garage.env", profile="/p.yaml", path="/a:/b")
    assert chair_service.unit_args(full) == {"label": "chair", "interval": "60", "profile": "/p.yaml", "env_file": "/h/garage.env"}
    bare = chair_service.unit_text("/usr/local/bin/cox", "/ws", "night", 90, None)
    assert chair_service.unit_args(bare) == {"label": "night", "interval": "90", "profile": None, "env_file": None}


def test_unit_args_is_none_for_text_that_does_not_run_the_chair() -> None:
    assert chair_service.unit_args("[Service]\nExecStart=/usr/bin/other serve --label x\n") is None
    assert chair_service.unit_args("") is None


def test_chair_run_accepts_the_flags_the_unit_passes_it() -> None:
    a = cli.build_parser().parse_args(["chair", "run", "--label", "chair", "--interval", "60", "--profile", "/p.yaml"])
    assert (a.label, a.interval, a.profile) == ("chair", 60.0, "/p.yaml")


@pytest.fixture
def home(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/local/bin/cox")
    (tmp_path / "profile.yaml").write_text("workspace_dir: /ws\n")
    return tmp_path


def _service(*flags: str) -> int:
    return cli.main(["chair", "service", *flags])


def test_install_writes_the_unit_and_prints_the_three_systemctl_lines(home: Path, capsys) -> None:
    assert _service("--install", "--label", "chair", "--profile", str(home / "profile.yaml")) == 0
    out = capsys.readouterr().out
    path = chair_service.unit_path(home)
    assert path.read_text().splitlines()[4:6] == [
        f"ExecStart=/usr/local/bin/cox chair run --label chair --interval 60 --profile {home}/profile.yaml",
        "WorkingDirectory=/ws",
    ]
    assert out == f"{path}\n" + "\n".join(chair_service.systemctl_lines()) + "\n"


def test_install_expands_a_tilde_workspace_to_an_absolute_working_directory(home: Path) -> None:
    (home / "profile.yaml").write_text("workspace_dir: ~/ws\n")
    assert _service("--install", "--profile", str(home / "profile.yaml")) == 0
    assert f"WorkingDirectory={home}/ws\n" in chair_service.unit_path(home).read_text()


def test_install_writes_one_path_line_that_starts_with_the_cox_dir_and_the_graphs_venv(home: Path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin")
    (home / "profile.yaml").write_text(f"workspace_dir: /ws\nharness_dir: {home}/graphs\n")
    assert _service("--install", "--profile", str(home / "profile.yaml")) == 0
    lines = [ln for ln in chair_service.unit_path(home).read_text().splitlines() if ln.startswith("Environment=PATH=")]
    assert len(lines) == 1
    entries = lines[0].removeprefix("Environment=PATH=").split(":")
    assert entries[0] == "/usr/local/bin"
    assert f"{home}/graphs/.venv/bin" in entries
    assert entries[-1] == "/usr/bin"


def test_install_sets_the_profiles_lane_tmpdir_and_the_lander_install_does_too(home: Path) -> None:
    (home / "profile.yaml").write_text("workspace_dir: /ws\nlane_tmpdir: /srv/scratch/cox\n")
    assert _service("--install", "--profile", str(home / "profile.yaml")) == 0
    assert cli.main(["lander", "service", "--install", "--profile", str(home / "profile.yaml")]) == 0
    for path in (chair_service.unit_path(home), home / ".config/systemd/user/coxswain-lander.service"):
        assert "Environment=TMPDIR=/srv/scratch/cox\nExecStartPre=-mkdir -p -m 0700 /srv/scratch/cox\n" in path.read_text()


def test_install_refuses_a_lane_tmpdir_systemd_would_split_writes_the_default_and_warns(home: Path, capsys) -> None:
    (home / "profile.yaml").write_text("workspace_dir: /ws\nlane_tmpdir: /srv/my scratch\n")
    assert _service("--install", "--profile", str(home / "profile.yaml")) == 0
    text = chair_service.unit_path(home).read_text()
    assert "my scratch" not in text and "Environment=TMPDIR=/var/tmp/coxswain-" in text
    assert "chair service: warning: lane_tmpdir '/srv/my scratch'" in capsys.readouterr().err


def test_status_prints_what_install_wrote(home: Path, capsys) -> None:
    _service("--install", "--profile", str(home / "profile.yaml"))
    capsys.readouterr()
    assert _service("--status") == 0
    assert capsys.readouterr().out == chair_service.unit_path(home).read_text()


def test_status_before_any_install_names_the_missing_path(home: Path, capsys) -> None:
    assert _service("--status") == 0
    assert capsys.readouterr().out == f"no unit at {chair_service.unit_path(home)}\n"


def test_install_refuses_when_cox_is_not_on_path(home: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
    assert _service("--install", "--profile", str(home / "profile.yaml")) == 2
    assert capsys.readouterr().out == "chair service: cox is not on PATH\n"
    assert not chair_service.unit_path(home).exists()


def test_unit_inputs_name_the_unit_that_asked_in_the_cox_refusal(tmp_path: Path, monkeypatch) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    profile = tmp_path / "profile.yaml"
    assert cli._chair_unit_inputs(None, None, profile) == cli._ChairUnitRefusal("chair service: cox is not on PATH")
    assert cli._chair_unit_inputs(None, None, profile, unit="worker service") == cli._ChairUnitRefusal(
        "worker service: cox is not on PATH"
    )


def test_install_refuses_a_label_systemd_would_split(home: Path, capsys) -> None:
    assert _service("--install", "--label", "my chair", "--profile", str(home / "profile.yaml")) == 2
    assert capsys.readouterr().out.startswith("chair service: systemd would split or expand --label;")
    assert not chair_service.unit_path(home).exists()


def test_install_loads_garage_env_only_when_that_file_exists(home: Path) -> None:
    garage = home / ".config/agent-tools/garage.env"
    garage.parent.mkdir(parents=True)
    garage.write_text("A=b\n")
    _service("--install", "--profile", str(home / "profile.yaml"))
    assert f"EnvironmentFile=-{garage}" in chair_service.unit_path(home).read_text()


def test_install_refuses_an_environment_file_with_export_lines(home: Path, capsys) -> None:
    garage = home / ".config/agent-tools/garage.env"
    garage.parent.mkdir(parents=True)
    garage.write_text("export A=b\n")
    assert _service("--install", "--profile", str(home / "profile.yaml")) == 2
    assert capsys.readouterr().out.startswith(f"chair service: {garage} has export lines (1)")
    assert not chair_service.unit_path(home).exists()


def test_service_with_neither_flag_prints_its_help(home: Path, capsys) -> None:
    assert _service() == 0
    assert "usage: cox chair service" in capsys.readouterr().out
    assert not chair_service.unit_path(home).exists()


def test_the_tick_unit_stops_only_the_tick_so_a_stop_or_restart_leaves_its_lands_running() -> None:
    for env in ("/h/garage.env", None):
        text = chair_service.unit_text("/usr/local/bin/cox", "/ws", "chair", 60, env, "/p.yaml", "/usr/bin")
        service = text.split("[Service]\n", 1)[1].split("\n\n", 1)[0].splitlines()
        assert service.count("KillMode=process") == 1


LEGACY_UNIT = (
    "[Unit]\nDescription=Coxswain autonomous chair\n\n[Service]\nExecStart=/c chair run --label x --interval 60\n"
    "Restart=on-failure\nRestartSec=30\n\n[Install]\nWantedBy=default.target\n"
)


def test_with_kill_mode_adds_the_line_at_the_end_of_the_service_section_and_leaves_the_rest() -> None:
    assert chair_service.with_kill_mode(LEGACY_UNIT) == LEGACY_UNIT.replace(
        "RestartSec=30\n\n[Install]", "RestartSec=30\nKillMode=process\n\n[Install]"
    )


def test_with_kill_mode_replaces_another_kill_mode_and_is_a_fixed_point() -> None:
    other = LEGACY_UNIT.replace("Restart=on-failure\n", "Restart=on-failure\nKillMode=control-group\n")
    once = chair_service.with_kill_mode(other)
    assert "KillMode=control-group" not in once and once.count("KillMode=process") == 1
    assert chair_service.with_kill_mode(once) == once
    rendered = chair_service.unit_text("/c", "/ws", "x", 60, None)
    assert chair_service.with_kill_mode(rendered) == rendered


def test_with_kill_mode_handles_a_last_section_and_no_service_section() -> None:
    assert chair_service.with_kill_mode("[Service]\nExecStart=/c") == "[Service]\nExecStart=/c\nKillMode=process\n"
    assert chair_service.with_kill_mode("[Unit]\nDescription=x\n") == "[Unit]\nDescription=x\n"
