"""Check scope for a rectify build: the whole unit suite of every package the branch's own work touches.

A rectify task's phase branch already holds the conflicted merge, so a diff against it names only the files the
resolution touched. The branch's own work is judged against its parent instead, and a touched package runs whole.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.check_deps import load_dep_map
from harness.check_scope import TOUCHED_ONLY, TOUCHED_TIMEOUT_S, is_test_file, pytest_component, select_checks
from harness.epic_context import git_in

_WHOLE = "whole"


def _whole(check: Mapping[str, object]) -> dict[str, object]:
    """The check as it runs here: a `TOUCHED_ONLY` suite runs whole, so it takes the longer timeout it is given there."""
    return {**check, "timeout": check.get("timeout", TOUCHED_TIMEOUT_S)} if check.get(TOUCHED_ONLY) else dict(check)


def _nul_paths(listing: str) -> list[str]:
    return [p for p in listing.split("\0") if p]


def integrate_lane_checks(
    worktree: Path, parent_ref: str, checks: Sequence[Mapping[str, object]]
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Edge. The checks the branch's own work (`parent_ref...HEAD` in `worktree`, from the merge base, so a parent that
    has moved on adds nothing) can affect, each whole, and the selection. On any git or map error every check, with a
    reason: a `TOUCHED_ONLY` suite is what this scope exists to run whole."""
    whole = [_whole(c) for c in checks]
    known = [c for c in (pytest_component(str(check.get("cmd", ""))) for check in checks) if c]

    def everything(why: str) -> tuple[list[dict[str, object]], dict[str, object]]:
        return whole, {
            "components_run": known,
            "components_skipped": [],
            "narrowed": dict.fromkeys(known, _WHOLE),
            "tests": {},
            "added_tests": [],
            "reason": dict.fromkeys(known or ["*"], f"fallback {why}"),
        }

    span = f"{parent_ref}...HEAD"
    ok, changed = git_in("-C", str(worktree), "diff", "--name-only", "--no-renames", "-z", span)
    added_ok, added = git_in("-C", str(worktree), "diff", "--name-only", "--no-renames", "-z", "--diff-filter=A", span)
    if not (ok and added_ok):
        return everything(f"diff unreadable: {changed if not ok else added}")
    try:
        dep_map = load_dep_map(worktree, known)
        import_map = {
            "components": dep_map.components,
            "test_reach": dep_map.test_reach,
            "unresolved": dep_map.unresolved,
            "test_imports": dep_map.test_imports,
        }
        added_tests = [p for p in _nul_paths(added) if is_test_file(p)]
        scoped = select_checks(whole, _nul_paths(changed), added_tests, import_map, whole=True)
    except Exception as exc:  # fail open: whatever broke, the full list still runs
        return everything(f"import map failed: {type(exc).__name__}: {exc}")
    return list(scoped.checks), scoped.selection
