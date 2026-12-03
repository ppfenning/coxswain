"""Conflict markers left in a rectify build: where they are, and the refusal that names the first.

A rectify task is built on a merge that was committed with its markers. A patch that leaves them fails the unwired check
with a syntax error, after the build has been paid for; this module lets the build gate refuse it at once, saying where.
The marker rule is `lane_merge.has_markers`, applied to one line at a time.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.epic_context import git_raw
from harness.escalate import touched_paths
from harness.lane_merge import has_markers

# `<phase>-rectify`, then `-2`, `-3`, ...: the ids `landing_ops.rectify_task` files.
_RECTIFY = re.compile(r"-rectify(?:-(?:[2-9]|[1-9][0-9]+))?$")


def marker_lines(files: Mapping[str, str]) -> list[tuple[str, int]]:
    """Pure. (path, 1-based line number) of every line that starts a conflict marker, paths sorted, lines ascending."""
    return [
        (path, number)
        for path in sorted(files)
        for number, line in enumerate(files[path].splitlines(keepends=True), 1)
        if has_markers(line)
    ]


def refusal(found: Sequence[tuple[str, int]]) -> str | None:
    """Pure. `markers remain in <file>:<line>` for the first location, with the count of the rest; None when none."""
    if not found:
        return None
    path, number = found[0]
    rest = len(found) - 1
    return f"markers remain in {path}:{number}" + (f" (and {rest} more)" if rest else "")


def is_rectify_task(task: str) -> bool:
    """Pure. Whether `task` is named like a rectify task: `<phase>-rectify`, `<phase>-rectify-2`, `-3`, ..."""
    return _RECTIFY.search(task) is not None


def changed_files(worktree: Path, patch: str) -> dict[str, str]:
    """Edge. Path to text of every file `worktree`'s HEAD changes against its first parent, and every file `patch`
    touched, that is still a readable regular file there. Reused by the rectify prompt for the same listing."""
    ok, out = git_raw("diff", "--name-only", "--diff-filter=d", "HEAD^1", "HEAD", cwd=worktree)
    committed: list[str] = out.splitlines() if ok else []
    paths: list[str] = sorted(set(committed) | set(touched_paths(patch)))
    found: dict[str, str] = {}
    for path in paths:
        target = worktree / path
        if not target.is_file():
            continue
        try:
            found[path] = target.read_text(errors="replace")
        except OSError:
            continue
    return found
