"""The shared venv's editable install, kept pointing at its checkout after a lane's checks.

A lane worktree's `.venv` links to the checkout's (`worktree.link_venv`). A check that runs `uv run` in a linked tree
without UV_NO_SYNC syncs that venv to the tree it ran in, so the editable finder maps `agent_tools` and the rest into
it; once that tree is gone every later lane subprocess fails its imports (2026-12-08: a README-render test's temp clone,
then "No module named 'agent_tools'" in the smoke on every host). After each check run the guard reads the finder's
MAPPING and, when a package points outside the checkout, re-runs the lane's frozen sync in the checkout and says so.
"""

from __future__ import annotations

import ast
import os
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePath
from typing import Any

from harness import bounded_proc

# The lane toolchain's own frozen sync of the checkout's one venv (`agent_tools.setup_install.SYNC_ARGV`); a
# cartridge's `landing_areas.sync` replaces it.
SYNC_ARGV = ("uv", "sync", "--frozen", "--all-extras", "--inexact", "-q")
RESTORED_CHECK = "shared-venv:restored"
_FINDER_GLOB = "lib/python*/site-packages/__editable__*_finder.py"
# Variables that would point the sync at some other environment than the checkout's own `.venv`.
_FOREIGN_ENV = ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_NO_SYNC")


def finder_mapping(text: str) -> dict[str, str]:
    """The `MAPPING` dict an `__editable__` finder file assigns, package name to path; empty when it has none."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        else:
            continue
        if value is None or not any(isinstance(t, ast.Name) and t.id == "MAPPING" for t in targets):
            continue
        try:
            mapping = ast.literal_eval(value)
        except (ValueError, TypeError, SyntaxError):
            return {}
        return {str(k): str(v) for k, v in mapping.items()} if isinstance(mapping, dict) else {}
    return {}


def stale_packages(mapping: Mapping[str, str], checkout: str, resolve: Callable[[str], str] = lambda p: p) -> list[str]:
    """Pure given `resolve` (the edge passes `os.path.realpath`). The packages of `mapping` whose path is not under
    `checkout`, sorted."""
    root = PurePath(resolve(checkout))
    return sorted(name for name, path in mapping.items() if not PurePath(resolve(path)).is_relative_to(root))


def sync_argv_of(landing_areas: Mapping[str, object]) -> tuple[str, ...]:
    """The cartridge's `landing_areas.sync` as argv (a string is split as a shell would), else `SYNC_ARGV`."""
    declared = landing_areas.get("sync")
    if isinstance(declared, str):
        try:
            words = shlex.split(declared)
        except ValueError:
            words = []
    elif isinstance(declared, list):
        words = [str(w) for w in declared]
    else:
        words = []
    return tuple(words) or SYNC_ARGV


def restored_row(checks: Sequence[str], stale: Sequence[str], synced: bool, detail: str, still: Sequence[str]) -> dict[str, object]:
    """The `shared-venv:restored` evidence row: which checks of the run moved the mapping, which packages it moved, and
    whether the re-sync put them back. A failed re-sync is said, never failed: the task's own checks decide it."""
    moved = f"the checks {', '.join(checks) or '(none)'} left {', '.join(stale)} mapped outside the checkout"
    if not synced:
        outcome = f"the re-sync failed: {detail}" if detail else "the re-sync failed"
    elif still:
        outcome = f"re-synced, but {', '.join(still)} still mapped outside the checkout"
    else:
        outcome = "re-synced, and the mapping is back under the checkout"
    return {"check": RESTORED_CHECK, "output": f"{moved}; {outcome}"}


def _finders(venv: Path) -> list[Path]:
    return sorted(venv.glob(_FINDER_GLOB))


def _stale(finders: Sequence[Path], checkout: Path) -> list[str]:
    mapping: dict[str, str] = {}
    for finder in finders:
        try:
            mapping.update(finder_mapping(finder.read_text(encoding="utf-8")))
        except OSError:
            continue
    return stale_packages(mapping, str(checkout), os.path.realpath)


def guard(worktree: Path, checks: Sequence[str], sync_argv: Sequence[str] = SYNC_ARGV) -> list[dict[str, object]]:
    """Edge. After `checks` ran in `worktree`: when its `.venv` links to a shared venv whose editable finder maps a
    package outside that venv's checkout (the link target's parent), run `sync_argv` there and re-read the mapping.
    One `restored_row`, or none when nothing is linked, the venv has no finder, or the mapping is intact."""
    link = Path(worktree) / ".venv"
    if not link.is_symlink():
        return []
    venv = link.resolve()
    checkout = venv.parent
    finders = _finders(venv)
    stale = _stale(finders, checkout) if finders else []
    if not stale:
        return []
    env = {k: v for k, v in os.environ.items() if k not in _FOREIGN_ENV}
    try:
        done = bounded_proc.completed(list(sync_argv), cwd=checkout, env=env, capture_output=True, text=True)
        synced, detail = done.returncode == 0, "\n".join(s for s in (done.stdout.strip(), done.stderr.strip()) if s)
    except OSError as error:
        synced, detail = False, str(error)
    return [restored_row(checks, stale, synced, detail[-2000:], _stale(_finders(venv), checkout))]


def _say(row: dict[str, object]) -> None:
    print(f"{row['check']}: {row['output']}", file=sys.stderr)


def run_guarded(
    run: Callable[..., Sequence[dict[str, object]]],
    worktree: Path,
    checks: Sequence[Mapping[str, object]],
    *,
    sync_argv: Sequence[str] = SYNC_ARGV,
    record: Callable[[dict[str, object]], None] = _say,
    **kwargs: Any,
) -> list[dict[str, object]]:
    """Edge. `run(worktree, checks, **kwargs)` followed by `guard`; each `shared-venv:restored` row goes to `record`."""
    results = list(run(worktree, checks, **kwargs))
    for row in guard(worktree, [str(c.get("name")) for c in checks], sync_argv):
        record(row)
    return results
