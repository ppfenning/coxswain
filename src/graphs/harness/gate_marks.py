"""Waiter marks for the repository gate lock.

A lane that waits for the gate lock leaves one empty file named `<pid>-<thread id>` in
`MARKS_DIR` under the git common dir, so a reader can count who is queued. This module owns
the mark format and the edge that writes and removes marks; it never reads the directory.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

MARKS_DIR = "coxswain-gate-waiters"


def mark_name(pid: int, thread_id: int) -> str:
    return f"{pid}-{thread_id}"


def parse_mark(name: str) -> tuple[int, int] | None:
    """Return (pid, thread id) for a name `mark_name` could have built, else None."""
    parts = name.split("-")
    if len(parts) != 2 or not all(p.isascii() and p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1])


def enter_wait(common: Path) -> Path:
    """Create this lane's mark under the common dir and return its path."""
    marks = common / MARKS_DIR
    marks.mkdir(parents=True, exist_ok=True)
    mark = marks / mark_name(os.getpid(), threading.get_ident())
    mark.touch()
    return mark


def leave_wait(mark: Path) -> None:
    """Remove a mark; a file whose name is not a mark is left alone, and a second call is a no-op."""
    if parse_mark(mark.name) is not None:
        mark.unlink(missing_ok=True)
