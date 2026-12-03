"""Conflict markers left in a rectify build: where they are, and the refusal that names the first.

A rectify task is built on a merge that was committed with its markers. A patch that leaves them fails the unwired check
with a syntax error, after the build has been paid for; this module lets the build gate refuse it at once, saying where.
The marker rule is `lane_merge.has_markers` applied to one line at a time, and a bare `=======` separator as well, but
only in a file that held a conflict at the task's base: a build that deletes the other markers but leaves it still fails
the syntax check, while a heading underline elsewhere is not the build's to touch. `lane_merge.has_markers` itself
ignores it, since the lander's guards must not trip on a heading underline.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from harness.epic_context import git_raw
from harness.lane_merge import has_markers

# `<phase>-rectify`, then `-2`, `-3`, ...: the ids `landing_ops.rectify_task` files.
_RECTIFY = re.compile(r"-rectify(?:-(?:[2-9]|[1-9][0-9]+))?$")


def _is_marker(path: str, line: str, conflicted: Collection[str]) -> bool:
    """Pure. Whether `line` of `path` is a conflict marker; `=======` is one only in a path of `conflicted`."""
    return has_markers(line) or (line.rstrip("\r\n") == "=======" and path in conflicted)


def marker_lines(files: Mapping[str, str], conflicted: Collection[str]) -> list[tuple[str, int]]:
    """Pure. (path, 1-based line number) of every line that starts a conflict marker, paths sorted, lines ascending.
    `conflicted` is the paths that held a conflict at the task's base."""
    return [
        (path, number)
        for path in sorted(files)
        for number, line in enumerate(files[path].splitlines(keepends=True), 1)
        if _is_marker(path, line, conflicted)
    ]


def refusal_check(left: str) -> dict[str, object]:
    """Pure. The failed-check row the marker refusal is stored as, so the task's next build is shown `left`."""
    return {"name": "conflict_markers", "passed": False, "outcome": "failed", "exit_code": 1, "output_tail": left}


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


def rectify_listing(ranges: Sequence[str]) -> str:
    """Pure. The prompt block naming each conflicted file and its marker line range; '' when `ranges` is empty."""
    if not ranges:
        return ""
    return "\n".join([
        "## Conflict markers to remove",
        "The tree holds a merge committed with its conflict markers. Resolve each block, and leave no `<<<<<<<`,"
        " `|||||||`, `=======` or `>>>>>>>` line in any file. A build that leaves one is refused with"
        " `markers remain in <file>:<line>`. Marker lines, first-last:",
        *(f"- {line}" for line in ranges),
    ])


def rectify_note(task: str, worktree: Path) -> str:
    """Edge. `rectify_listing` of the markers `worktree` holds, for `task`'s plan and build prompts; '' for any task
    that is not a rectify task, with no git command run."""
    if not is_rectify_task(task):
        return ""
    conflicted = conflicted_paths(worktree)
    return rectify_listing(marker_ranges(marker_lines(marked_files(worktree, conflicted), conflicted)))


def conflicted_paths(worktree: Path, rev: str = "HEAD") -> frozenset[str]:
    """Edge. Tracked text files of the tree at `rev` that hold a `<<<<<<<` line: the merge committed with its markers.
    `git diff --diff-filter=U` finds nothing once the merge is committed, so the markers at the base are the record."""
    ok, out = git_raw("grep", "-l", "-z", "-I", "-E", r"^<<<<<<<( |\r?$)", rev, cwd=worktree)
    prefix = f"{rev}:"
    return frozenset(p.removeprefix(prefix) for p in out.split("\0") if p) if ok else frozenset()


def marked_files(worktree: Path, conflicted: Collection[str]) -> dict[str, str]:
    """Edge. Path to text of every tracked text file in the tree that holds a marker line; a bare `=======` is looked
    for only in `conflicted`."""
    # Candidates only: `marker_lines` applies the exact rule.
    ok, out = git_raw("grep", "-l", "-z", "-I", "-E", r"^(<<<<<<<|\|\|\|\|\|\|\||>>>>>>>)", cwd=worktree)
    hits = {p for p in out.split("\0") if p} if ok else set()
    if conflicted:
        paths = [f":(literal){p}" for p in sorted(conflicted)]
        ok, out = git_raw("grep", "-l", "-z", "-I", "-E", r"^=======\r?$", "--", *paths, cwd=worktree)
        hits |= {p for p in out.split("\0") if p} if ok else set()
    found: dict[str, str] = {}
    for path in sorted(hits):
        target = worktree / path
        if not target.is_file():
            continue
        try:
            found[path] = target.read_text(errors="replace")
        except OSError:
            continue
    return found
