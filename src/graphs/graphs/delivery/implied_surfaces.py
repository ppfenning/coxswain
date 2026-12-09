"""Surfaces a new file implies: the registry a new cli module joins, and the timings a new smoke file joins.

One rule table feeds both uses, so decompose's completion and the checkpoint's expectation cannot drift apart.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import NamedTuple

__all__ = ["complete_surfaces", "implied_by", "implied_paths"]

TIMINGS = "smoke/timings.json"


class _Rule(NamedTuple):
    new_file: re.Pattern[str]
    implied: tuple[str, ...]
    checkpoint: bool  # the checkpoint refuses a build that leaves these paths untouched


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


def _pairs(surfaces: Sequence[str], rules: Sequence[_Rule]) -> list[tuple[str, str]]:
    """(implied path, new surface that implies it) in surface order; a path appears once."""
    pairs = [
        (path, _path(s))
        for s in surfaces
        if s.strip().endswith("(new)")
        for rule in rules
        if rule.new_file.fullmatch(_path(s))
        for path in rule.implied
    ]
    return [(path, source) for i, (path, source) in enumerate(pairs) if path not in {p for p, _ in pairs[:i]}]


def implied_by(surfaces: Sequence[str]) -> list[tuple[str, str]]:
    """Every (implied path, new surface that implies it) pair, whether or not the path is already listed."""
    return _pairs(surfaces, RULES)


def implied_paths(surfaces: Sequence[str]) -> list[str]:
    """The paths a build must touch because of the new files in `surfaces`; empty when no new cli module is listed."""
    return [path for path, _ in _pairs(surfaces, tuple(r for r in RULES if r.checkpoint))]


def complete_surfaces(surfaces: Sequence[str], repo_paths: Collection[str]) -> list[str]:
    """`surfaces` plus each implied path not yet listed; a `(new)` marker on an existing timings file is dropped."""
    kept = [_path(s) if _path(s) == TIMINGS and TIMINGS in repo_paths else s for s in surfaces]
    listed = {_path(s) for s in kept}
    others = _pairs(surfaces, tuple(r for r in RULES if not r.checkpoint))
    wanted = dict.fromkeys([*implied_paths(surfaces), *(path for path, _ in others)])
    return [*kept, *(path for path in wanted if path not in listed)]
