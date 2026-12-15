"""Shared by the tests that prove a cartridge writer keeps the file's comments: the setup and the line diffs."""

from __future__ import annotations

import difflib
from pathlib import Path


def write_team_cartridge(tmp_path: Path, text: str) -> tuple[Path, Path]:
    """A profile naming a temp workspace and a temp team cartridge holding `text`; returns (profile, cartridge)."""
    (tmp_path / "ws").mkdir()
    cartridge_dir = tmp_path / "cartridges" / "example-team"
    cartridge_dir.mkdir(parents=True)
    cartridge = cartridge_dir / "cartridge.yaml"
    cartridge.write_text(text, encoding="utf-8")
    profile = tmp_path / "profile.yaml"
    profile.write_text(
        f"workspace_dir: {tmp_path / 'ws'}\nteam: example-team\ncartridges_dir: {tmp_path / 'cartridges'}\n",
        encoding="utf-8",
    )
    return profile, cartridge


def _edits(before: str, after: str) -> list[tuple[str, list[str], list[str]]]:
    """The non-equal line ranges between two texts, as (tag, lines before, lines after)."""
    a, b = before.splitlines(), after.splitlines()
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return [(tag, a[i1:i2], b[j1:j2]) for tag, i1, i2, j1, j2 in ops if tag != "equal"]


def _comments(text: str) -> list[str]:
    return [line for line in text.splitlines() if "#" in line]
