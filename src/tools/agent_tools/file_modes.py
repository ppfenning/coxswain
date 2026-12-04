"""Explicit file modes for what the install commands write, so the process umask never decides them."""

from __future__ import annotations

import os
from pathlib import Path

UNIT_MODE = 0o644  # a unit, timer or launchd agent: it names the env file and carries no secret


def write_unit_text(path: Path, text: str) -> None:
    """Edge. Write a unit, timer or launchd agent and chmod it to UNIT_MODE; env and token files keep their own 0600 writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(UNIT_MODE)
