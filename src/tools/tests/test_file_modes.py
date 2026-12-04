from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from agent_tools.cli_doctor import _execute_step
from agent_tools.file_modes import write_unit_text


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _written_under(umask: int, path: Path) -> None:
    previous = os.umask(umask)
    try:
        write_unit_text(path, "text\n")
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


def _doctor_wrote(step: dict, umask: int) -> None:
    previous = os.umask(umask)
    try:
        assert _execute_step(step) is None
    finally:
        os.umask(previous)


@pytest.mark.parametrize("name", ["x.service", "x.timer", "x.plist", "x.unitlike"])
def test_a_doctor_write_step_declared_a_unit_is_0644_under_umask_002_whatever_its_suffix(tmp_path: Path, name: str) -> None:
    path = tmp_path / "u" / name
    _doctor_wrote({"op": "write", "path": str(path), "text": "t\n", "unit": True}, 0o002)
    assert _mode(path) == 0o644
    assert path.read_text(encoding="utf-8") == "t\n"


def test_a_doctor_write_step_not_declared_a_unit_follows_the_umask_even_on_a_unit_suffix(tmp_path: Path) -> None:
    path = tmp_path / "u" / "seat.service"
    _doctor_wrote({"op": "write", "path": str(path), "text": "t\n"}, 0o077)
    assert _mode(path) == 0o600
    assert path.read_text(encoding="utf-8") == "t\n"
