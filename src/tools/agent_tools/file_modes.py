"""Explicit file modes for what the install commands write, so the process umask never decides them."""

from __future__ import annotations

import os
from pathlib import Path

UNIT_MODE = 0o644  # a unit, timer or launchd agent: it names the env file and carries no secret
SECRET_MODE = 0o600  # a file that holds a value, readable by its owner only


def write_text_at_mode(path: Path, text: str, mode: int) -> None:
    """Edge. Creates the parent, writes `text`, then chmods to exactly `mode`; a new file starts owner-only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(mode)
