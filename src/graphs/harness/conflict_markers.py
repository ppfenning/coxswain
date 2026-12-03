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


def marker_ranges(found: Sequence[tuple[str, int]]) -> list[str]:
    """Pure. One `path: first-last` per file of `marker_lines` output, paths sorted; one marker line reads `n-n`."""
    spans: dict[str, list[int]] = {}
    for path, number in found:
        spans.setdefault(path, []).append(number)
    return [f"{path}: {min(spans[path])}-{max(spans[path])}" for path in sorted(spans)]


def rectify_listing(task: str, ranges: Sequence[str]) -> str:
    """Pure. The prompt block naming each conflicted file and its marker line range; '' for a task that is not a
    rectify task, or when `ranges` is empty."""
    if not ranges or not is_rectify_task(task):
        return ""
    return "\n".join([
        "## Conflict markers to remove",
        "The tree holds a merge committed with its conflict markers. Resolve each block, and leave no `<<<<<<<`,"
        " `|||||||`, `=======` or `>>>>>>>` line in any file. Marker lines, first-last:",
        *(f"- {line}" for line in ranges),
    ])


def rectify_note(task: str, worktree: Path) -> str:
    """Edge. `rectify_listing` of the markers `worktree` holds, for `task`'s plan and build prompts; '' for any task
    that is not a rectify task, with no git command run."""
    if not is_rectify_task(task):
        return ""
    return rectify_listing(task, marker_ranges(marker_lines(changed_files(worktree, ""))))


def changed_files(worktree: Path, patch: str) -> dict[str, str]:
    """Edge. Path to text of every readable regular file in `worktree` that still holds a marker line (`git grep`
    over the whole tree), that HEAD changes against its first parent, or that `patch` touched."""
    ok, out = git_raw("diff", "--name-only", "--diff-filter=d", "HEAD^1", "HEAD", cwd=worktree)
    committed: list[str] = out.splitlines() if ok else []
    # Candidates only: `marker_lines` applies the exact rule. A file the patch did not touch can still hold markers.
    ok, out = git_raw("grep", "-l", "-z", "-I", "-E", r"^(<<<<<<<|\|\|\|\|\|\|\||>>>>>>>)", cwd=worktree)
    marked: list[str] = [p for p in out.split("\0") if p] if ok else []
    paths: list[str] = sorted(set(committed) | set(marked) | set(touched_paths(patch)))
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
