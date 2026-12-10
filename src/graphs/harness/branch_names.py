"""What each in-flight initiative branch adds relative to main: new file paths and the top-level names in Python files.

The decompose launch passes this as `branch_added`, so a task that uses code a branch has not landed yet can be told
to wait on that branch. A branch git cannot read maps to None, which is not the empty set an unchanged branch gives;
it never stops the launch."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path

from harness import bounded_proc


def names_in_source(source: str) -> frozenset[str]:
    """Top-level function, class and constant names of `source`; the empty set when it does not parse."""
    try:
        body = ast.parse(source).body
    except (SyntaxError, ValueError):
        return frozenset()
    return frozenset(
        name
        for node in body
        for name in _defined_by(node)
    )


def _defined_by(node: ast.stmt) -> tuple[str, ...]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return (node.name,)
    if isinstance(node, ast.AnnAssign):
        return (node.target.id,) if isinstance(node.target, ast.Name) else ()
    if isinstance(node, ast.Assign):
        return tuple(t.id for t in node.targets if isinstance(t, ast.Name))
    return ()


def parse_name_status(text: str) -> list[tuple[str, str]]:
    """`(status, path)` for each line of `git diff --name-status --no-renames` output; blank lines are dropped."""
    return [
        (status, path)
        for status, _, path in (line.partition("\t") for line in text.splitlines())
        if status and path
    ]


def _git(repo: Path, *args: str) -> str | None:
    """Edge: git's stdout in `repo`, or None when git fails, times out or cannot start."""
    try:
        done = bounded_proc.completed(
            ["git", "-c", "core.quotepath=off", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def _added_by_branch(repo: Path, branch: str, base: str) -> frozenset[str] | None:
    """Edge: the paths `branch` adds to `base` plus the names its added or changed .py files define; None when git
    cannot diff them."""
    listing = _git(repo, "diff", "--name-status", "--no-renames", "--diff-filter=AM", f"{base}...{branch}")
    if listing is None:
        return None
    rows = parse_name_status(listing)
    sources = (_git(repo, "show", f"{branch}:{path}") for _, path in rows if path.endswith(".py"))
    return frozenset(path for status, path in rows if status == "A").union(
        *(names_in_source(source) for source in sources if source is not None)
    )


def added_names_by_initiative(
    repo: Path | str, branches: Mapping[str, str], base: str
) -> dict[str, frozenset[str] | None]:
    """For each initiative id in `branches` (id to branch name), the file paths its branch adds relative to `base` and
    the top-level names defined in the Python files it adds or changes. An unreadable branch maps to None."""
    root = Path(repo)
    return {initiative: _added_by_branch(root, branch, base) for initiative, branch in branches.items()}
