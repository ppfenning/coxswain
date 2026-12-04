from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from agent_tools import setup_install
from agent_tools.cli_doctor import _execute_step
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
    assert written["unit"] is True
    results: list = []
    _under(umask, lambda: results.extend(_execute_step(step) for step in steps))
    assert results == [None] * len(steps)
    assert Path(written["path"]).name in ("coxswain-chair.service", "coxswain-chair.plist")
    assert _mode(Path(written["path"])) == 0o644


def test_a_seat_write_step_is_not_declared_a_unit(tmp_path: Path) -> None:
    [step] = setup_install._agent_steps({"builder": {"path": str(tmp_path / "builder.md"), "text": "seat\n"}})
    assert "unit" not in step


def test_a_write_step_not_declared_a_unit_follows_the_umask_even_on_a_unit_suffix(tmp_path: Path) -> None:
    step = {"op": "write", "path": str(tmp_path / "seat.service"), "text": "x\n"}
    _under(0o002, lambda: _execute_step(step))
    assert _mode(Path(step["path"])) == 0o664


def test_a_write_step_declared_a_unit_lands_at_0644_on_any_suffix(tmp_path: Path) -> None:
    step = {"op": "write", "path": str(tmp_path / "drop-in.conf"), "text": "x\n", "unit": True}
    _under(0o002, lambda: _execute_step(step))
    assert _mode(Path(step["path"])) == 0o644
