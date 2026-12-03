from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from agent_tools.cli_doctor import _execute_step
from agent_tools.file_modes import UNIT_MODE, write_text_at_mode


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _written_under(umask: int, path: Path) -> None:
    previous = os.umask(umask)
    try:
        write_text_at_mode(path, "text\n", UNIT_MODE)
    finally:
        os.umask(previous)


@pytest.mark.parametrize("umask", [0o002, 0o022, 0o077])
def test_the_unit_mode_is_exact_under_any_umask(tmp_path: Path, umask: int) -> None:
    path = tmp_path / "a" / "b" / "unit.service"
    _written_under(umask, path)
    assert _mode(path) == 0o644
    assert path.read_text(encoding="utf-8") == "text\n"


def test_a_rewrite_of_an_owner_only_file_ends_at_the_unit_mode(tmp_path: Path) -> None:
    path = tmp_path / "unit.timer"
    path.write_text("old\n", encoding="utf-8")
    path.chmod(0o600)
    _written_under(0o077, path)
    assert _mode(path) == 0o644


def test_a_doctor_write_step_on_a_service_path_is_the_unit_mode_under_umask_002(tmp_path: Path) -> None:
    path = tmp_path / "u" / "x.service"
    previous = os.umask(0o002)
    try:
        _execute_step({"op": "write", "path": str(path), "text": "t\n"})
    finally:
        os.umask(previous)
    assert _mode(path) == 0o644
    assert path.read_text(encoding="utf-8") == "t\n"
