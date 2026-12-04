from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from agent_tools import claude_token, setup_install
from agent_tools.cli_doctor import _execute_step
from agent_tools.cli_setup_store import _write_env_file
from agent_tools.file_modes import write_unit_text


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _under(umask: int, action) -> None:
    previous = os.umask(umask)
    try:
        action()
    finally:
        os.umask(previous)


def test_a_rewrite_of_an_owner_only_file_ends_at_the_unit_mode(tmp_path: Path) -> None:
    path = tmp_path / "unit.timer"
    path.write_text("old\n", encoding="utf-8")
    path.chmod(0o600)
    _under(0o077, lambda: write_unit_text(path, "text\n"))
    assert _mode(path) == 0o644


@pytest.mark.parametrize("umask", [0o002, 0o077])
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_the_chair_service_steps_the_doctor_runs_write_the_unit_at_0644(tmp_path: Path, platform: str, umask: int) -> None:
    home = str(tmp_path / "home")
    steps = setup_install.chair_service_steps(
        platform, home, "/bin/cox", str(tmp_path / "ws"), str(tmp_path / "profile.yaml"))
    [written] = [step for step in steps if step["op"] == "write"]
    results: list = []
    _under(umask, lambda: results.extend(_execute_step(step) for step in steps))
    assert results == [None] * len(steps)
    assert Path(written["path"]).name in ("coxswain-chair.service", "coxswain-chair.plist")
    assert _mode(Path(written["path"])) == 0o644


@pytest.mark.parametrize("umask", [0o000, 0o002, 0o077])
def test_the_units_env_file_is_0600_whatever_the_umask(tmp_path: Path, umask: int) -> None:
    path = tmp_path / "env" / "units.env"
    _under(umask, lambda: _write_env_file(path, "A=1\n"))
    assert _mode(path) == 0o600


@pytest.mark.parametrize("umask", [0o000, 0o002, 0o077])
def test_the_token_file_is_0600_whatever_the_umask(tmp_path: Path, umask: int) -> None:
    path = tmp_path / "t" / "token"
    _under(umask, lambda: claude_token.write_token(str(path), "x"))
    assert _mode(path) == 0o600
