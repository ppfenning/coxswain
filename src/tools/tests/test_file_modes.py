from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from agent_tools.file_modes import SECRET_MODE, UNIT_MODE, write_text_at_mode


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _written_under(umask: int, path: Path, mode: int) -> None:
    previous = os.umask(umask)
    try:
        write_text_at_mode(path, "text\n", mode)
    finally:
        os.umask(previous)


def test_the_two_modes_are_the_unit_and_secret_modes() -> None:
    assert (UNIT_MODE, SECRET_MODE) == (0o644, 0o600)


@pytest.mark.parametrize("umask", [0o002, 0o022, 0o077])
@pytest.mark.parametrize("mode", [UNIT_MODE, SECRET_MODE])
def test_the_mode_is_exact_under_any_umask(tmp_path: Path, umask: int, mode: int) -> None:
    path = tmp_path / "a" / "b" / "unit.service"
    _written_under(umask, path, mode)
    assert _mode(path) == mode
    assert path.read_text(encoding="utf-8") == "text\n"


def test_a_rewrite_of_an_owner_only_file_ends_at_the_unit_mode(tmp_path: Path) -> None:
    path = tmp_path / "unit.timer"
    _written_under(0o077, path, SECRET_MODE)
    _written_under(0o077, path, UNIT_MODE)
    assert _mode(path) == 0o644
