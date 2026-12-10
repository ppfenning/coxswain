"""Waiter marks for the repository gate lock.

A lane that waits for the gate lock leaves one empty file named `<pid>-<thread id>` in
`MARKS_DIR` under the git common dir, so a reader can count who is queued. This module owns
the mark format, the edge that writes and removes marks, and the edge that counts the live ones.
`should_claim_here` is the pure rule a worker applies to that count before it claims a phase.
"""

from __future__ import annotations

import fcntl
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


def should_claim_here(holder_present: bool, waiters: int) -> bool:
    """False when the lock has a holder and a waiter. Every phase ends at the smoke, which takes the lock, so such a
    phase is left for a host whose lock is free."""
    return not (holder_present and waiters >= 1)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_waiters(common: Path) -> int:
    """Edge. The marks under `common` that parse and whose process is alive; 0 when there is no marks directory."""
    try:
        names = [p.name for p in (common / MARKS_DIR).iterdir()]
    except OSError:
        return 0
    return sum(1 for parsed in map(parse_mark, names) if parsed is not None and _alive(parsed[0]))


def lock_is_held(lock_file: Path) -> bool:
    """Edge. Whether another open file description holds the flock on `lock_file`; a missing file is not held."""
    if not lock_file.exists():
        return False
    try:
        with open(lock_file, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle, fcntl.LOCK_UN)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False
