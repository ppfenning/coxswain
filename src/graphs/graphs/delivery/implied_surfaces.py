"""Surfaces a new file implies: the registry a new cli module joins, and the timings a new smoke file joins.

One rule table feeds both uses. Decompose completes a task's surfaces from it, and the checkpoint excuses the
registry and README a build touches for a new cli module, so the two cannot drift apart.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import NamedTuple

__all__ = ["complete_surfaces", "split_implied"]

TIMINGS = "smoke/timings.json"


class _Rule(NamedTuple):
    new_file: re.Pattern[str]
    implied: tuple[str, ...]
    # True: the checkpoint excuses these paths here. False: `lifecycle_patch.TEST_ADJACENT` already excuses them,
    # so the smoke rule is False only while `smoke/timings.json` stays in that set. Dropping it from the set re-scopes
    # a correct build; setting this True as well excuses the path twice. A test ties the two lists together.
    checkpoint: bool


# The cli rule names this monorepo's layout and is inert in any other repository.
RULES = (
    _Rule(
        re.compile(r"src/tools/agent_tools/cli_[^/]+\.py"),
        ("src/tools/agent_tools/cli.py", "src/tools/README.md"),
        True,
    ),
    _Rule(re.compile(r"smoke/test_[^/]+\.py"), (TIMINGS,), False),
)


def _path(surface: str) -> str:
    """The surface with any trailing `(new)` marker and surrounding space removed."""
    return surface.strip().removesuffix("(new)").strip()


def _is_new(surface: str) -> bool:
    return surface.strip().endswith("(new)")


def _pairs(surfaces: Sequence[str], rules: Sequence[_Rule]) -> list[tuple[str, str]]:
    """(implied path, new surface that implies it) in surface order; a path appears once, with its first source."""
    pairs = [
        (path, _path(s))
        for s in surfaces
        if _is_new(s)
        for rule in rules
        if rule.new_file.fullmatch(_path(s))
        for path in rule.implied
    ]
    first_source: dict[str, str] = {}
    for path, source in pairs:  # first seen wins; the dict is local and never leaves
        first_source.setdefault(path, source)
    return list(first_source.items())


def implied_paths(surfaces: Sequence[str]) -> list[str]:
    """The paths a new cli module in `surfaces` makes a build touch; empty when none is listed."""
    return [path for path, _ in _pairs(surfaces, tuple(r for r in RULES if r.checkpoint))]


def split_implied(outside: Sequence[str], surfaces: Sequence[str]) -> tuple[list[str], list[str]]:
    """`outside` split into (still outside, implied by a new surface in `surfaces`), each in order."""
    implied = set(implied_paths(surfaces))
    return [p for p in outside if p not in implied], [p for p in outside if p in implied]


def complete_surfaces(surfaces: Sequence[str], repo_paths: Collection[str]) -> tuple[list[str], list[str]]:
    """`surfaces` plus each implied path not yet listed, with a note per change.

    A `(new)` marker on an existing timings file is dropped. The notes are the lint lines for the task.
    """
    kept = [_path(s) if _is_new(s) and _path(s) == TIMINGS and TIMINGS in repo_paths else s for s in surfaces]
    listed = {_path(s) for s in kept}
    added = [(path, source) for path, source in _pairs(surfaces, RULES) if path not in listed]
    notes = [
        *(f"{_path(s)}: exists in the repository, so its (new) marker was dropped" for s, k in zip(surfaces, kept, strict=True) if s != k),
        *(f"added to surfaces: {path} (implied by {source}, which is a new surface)" for path, source in added),
    ]
    return [*kept, *(path for path, _ in added)], notes
