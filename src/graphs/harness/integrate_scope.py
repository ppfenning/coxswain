"""Check scope for a rectify build: the whole unit suite of every package the branch's own work touches.

A rectify task's phase branch already holds the conflicted merge, so a diff against it names only the files the
resolution touched. The branch's own work is judged against its parent instead, and a touched package runs whole.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from harness.check_deps import load_dep_map
from harness.check_scope import TOUCHED_ONLY, TOUCHED_TIMEOUT_S, ScopedChecks, _affected, is_test_file, pytest_component
from harness.epic_context import git_in

_WHOLE = "whole"


def _under(path: str, component: str) -> bool:
    return path.startswith(component + "/")


def _whole(check: Mapping[str, Any]) -> dict[str, Any]:
    """The check as it runs here: a `TOUCHED_ONLY` suite runs whole, so it takes the longer timeout it is given there."""
    return {**check, "timeout": check.get("timeout", TOUCHED_TIMEOUT_S)} if check.get(TOUCHED_ONLY) else dict(check)


def select_integrate_checks(
    checks: Sequence[Mapping[str, Any]],
    changed_paths: Sequence[str],
    added_tests: Collection[str],
    import_map: Mapping[str, Any],
) -> ScopedChecks:
    """Keep each `cd <dir> && pytest` check whole when a changed or added path is under <dir> or <dir> imports an
    affected component; drop it otherwise. Every other check passes through. An empty diff runs everything."""
    owners = [(pytest_component(str(c.get("cmd", ""))), c) for c in checks]
    known = [comp for comp, _ in owners if comp]
    added = sorted(added_tests)
    paths = [*changed_paths, *added]
    components = import_map["components"]
    seeds = {k: "changed" for k in {*components, *known} if any(_under(p, k) for p in paths)}
    reasons = _affected(components, seeds)

    def total(component: str) -> dict[str, int]:
        count = sum(1 for t in import_map["test_reach"] if _under(t, component))
        return {"selected": count, "total": count}

    if not paths:
        return ScopedChecks(
            tuple(_whole(c) for c in checks),
            {
                "components_run": known,
                "components_skipped": [],
                "narrowed": dict.fromkeys(known, _WHOLE),
                "tests": {k: total(k) for k in known},
                "added_tests": added,
                "reason": dict.fromkeys(known, "fallback empty diff"),
            },
        )
    run = [k for k in known if k in reasons]
    return ScopedChecks(
        tuple(_whole(c) for comp, c in owners if comp is None or comp in reasons),
        {
            "components_run": run,
            "components_skipped": [k for k in known if k not in reasons],
            "narrowed": dict.fromkeys(run, _WHOLE),
            "tests": {k: total(k) for k in run},
            "added_tests": added,
            "reason": {k: reasons[k] for k in run},
        },
    )


def _nul_paths(listing: str) -> list[str]:
    return [p for p in listing.split("\0") if p]


def integrate_lane_checks(
    worktree: Path, parent_ref: str, checks: Sequence[Mapping[str, object]]
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Edge. The checks the whole branch (`parent_ref` to HEAD in `worktree`) can affect, and the selection. On any
    git or map error every check, with a reason: a `TOUCHED_ONLY` suite is what this scope exists to run whole."""
    known = [c for c in (pytest_component(str(check.get("cmd", ""))) for check in checks) if c]

    def everything(why: str) -> tuple[list[dict[str, object]], dict[str, object]]:
        return [_whole(c) for c in checks], {
            "components_run": known,
            "components_skipped": [],
            "narrowed": dict.fromkeys(known, _WHOLE),
            "added_tests": [],
            "reason": dict.fromkeys(known or ["*"], f"fallback {why}"),
        }

    ok, changed = git_in("-C", str(worktree), "diff", "--name-only", "--no-renames", "-z", parent_ref, "HEAD")
    added_ok, added = git_in(
        "-C", str(worktree), "diff", "--name-only", "--no-renames", "-z", "--diff-filter=A", parent_ref, "HEAD"
    )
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
        scoped = select_integrate_checks(checks, _nul_paths(changed), added_tests, import_map)
    except Exception as exc:  # fail open: whatever broke, the full list still runs
        return everything(f"import map failed: {type(exc).__name__}: {exc}")
    return list(scoped.checks), scoped.selection
