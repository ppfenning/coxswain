"""Explicit file modes for what the install commands write, so the process umask never decides them."""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

UNIT_MODE = 0o644  # a unit, timer or launchd agent: it names the env file and carries no secret
OWNER_MODE = 0o600  # a secret-bearing profile or token file: owner read/write only


def write_unit_text(path: Path, text: str) -> None:
    """Edge. Write a unit, timer or launchd agent and chmod it to UNIT_MODE; env and token files keep their own 0600 writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(UNIT_MODE)


def write_owner_only(path: Path, text: str) -> None:
    """Edge. Write `text` atomically to a fresh 0600 temp file beside `path`, then rename it over `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temp_name, OWNER_MODE)
        os.replace(temp_name, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp_name)
        raise
