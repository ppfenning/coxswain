"""A symbol only another in-flight branch adds becomes a need on that initiative.

`needed_initiatives`, `names_in`, `added_names`, `main_names` and `with_symbol_needs` are pure and tested with literals.
`apply_symbol_needs` is the edge: it reads the checkout's tracked files and calls them.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["added_names", "apply_symbol_needs", "main_names", "names_in", "needed_initiatives", "with_symbol_needs"]

_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
_PATH = re.compile(r"\w[\w./-]*\w")


def needed_initiatives(
    body_names: Collection[str], main_names: Collection[str], branch_added: Mapping[str, Collection[str]]
) -> dict[str, list[str]]:
    """Initiative id to the sorted names of the body that only its branch adds; a name two branches add goes to the lower id."""
    wanted = set(body_names) - set(main_names)
    claimed: dict[str, list[str]] = {}
    taken: set[str] = set()
    for initiative in sorted(branch_added):
        mine = sorted((wanted & set(branch_added[initiative])) - taken)
        taken |= set(mine)
        if mine:
            claimed[initiative] = mine
    return claimed


def names_in(text: str) -> frozenset[str]:
    """Every identifier and every path-shaped token in `text`."""
    return frozenset([*_IDENTIFIER.findall(text), *_PATH.findall(text)])


def added_names(diff_text: str) -> frozenset[str]:
    """The names a unified diff adds: each `+` line's names and each changed file's path; context and removed lines count for nothing."""
    lines = diff_text.splitlines()
    paths = [line[6:] for line in lines if line.startswith("+++ b/")]
    body = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
    return names_in("\n".join([*paths, *body]))


def main_names(candidates: Collection[str], paths: Collection[str], texts: Iterable[str]) -> frozenset[str]:
    """The candidates that are a tracked path or appear in any tracked text."""
    found = set(candidates) & set(paths)
    for text in texts:
        found |= {n for n in set(candidates) - found if n in text}
    return frozenset(found)


def with_symbol_needs(
    tasks: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    needed: Mapping[str, Sequence[str]],
    first_phase: str,
) -> list[dict[str, Any]]:
    """New task dicts; each first-phase task gains the first live task of every needed initiative, and the symbol as a `lint` reason.

    An initiative with no live task in `rows` has nothing to wait on and is skipped.
    Never an edge on a task of this plan, never a duplicate.
    """
    plan_ids = {str(t["id"]) for t in tasks}
    target = {
        str(row["id"]): str(row["tasks"][0]["id"])
        for row in rows
        if str(row["id"]) in needed and row.get("tasks") and str(row["tasks"][0]["id"]) not in plan_ids
    }

    def carry(task: Mapping[str, Any]) -> dict[str, Any]:
        if str(task.get("phase")) != first_phase:
            return dict(task)
        have = list(task.get("needs") or [])
        edges = [target[i] for i in sorted(target) if target[i] not in have]
        reasons = [f"symbol need: {name} (added by {i})" for i in sorted(target) for name in needed[i]]
        return dict(task, needs=[*have, *edges], lint=[*(task.get("lint") or []), *reasons])

    return [carry(t) for t in tasks]


def _tracked_texts(paths: Sequence[str], checkout: str) -> Iterator[str]:
    """The text of each tracked file under `checkout`; a file that is gone or not text is skipped."""
    root = Path(checkout).expanduser()
    for path in paths:
        try:
            yield (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue


def apply_symbol_needs(
    tasks: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    branch_added: Mapping[str, Collection[str]],
    idea_text: str,
    listing: Sequence[Mapping[str, Any]],
    checkout: str,
    first_phase: str,
) -> list[dict[str, Any]]:
    """The edge: the plan with a need on each in-flight initiative that adds a name the idea or a task body uses.

    Without a checkout only tracked paths count as on main, so a symbol cannot be found there.
    """
    task_text = [f"{t.get('body') or ''}\n" + "\n".join(map(str, t.get("surfaces") or [])) for t in tasks]
    body = names_in("\n".join([idea_text, *task_text]))
    candidates = body & {n for names in branch_added.values() for n in names}
    paths = [str(row["path"]) for row in listing if row.get("path")]
    texts = _tracked_texts(paths, checkout) if checkout and candidates else ()
    on_main = main_names(candidates, paths, texts)
    return with_symbol_needs(tasks, rows, needed_initiatives(body, on_main, branch_added), first_phase)
