"""Other open initiatives as plain data: what decompose tells the model and which foreign needs it keeps.

A row is `{id, title, phases, tasks}`; a task row is `{id, phase, state, surfaces}`. Nothing here reads
the work store or a clock, so every function is tested with literal rows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["deterministic_needs", "foreign_need_ids", "open_rows", "render_open_initiatives"]

_NEW = " (new)"
_CLOSED = frozenset({"done", "dropped"})


def _path(surface: Any) -> str:
    text = str(surface)
    return text[: -len(_NEW)] if text.endswith(_NEW) else text


def open_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Rows keeping only tasks that are not done and not dropped; an initiative left with none is omitted."""
    kept = [
        dict(row, tasks=[dict(t) for t in row.get("tasks") or [] if str(t.get("state")) not in _CLOSED]) for row in rows
    ]
    return [row for row in kept if row["tasks"]]


def foreign_need_ids(rows: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """Task ids in the rows: the foreign ids a plan may keep in `needs`. The rows are already filtered by `open_rows`."""
    return frozenset(str(t["id"]) for row in rows for t in row["tasks"])


def render_open_initiatives(rows: Sequence[Mapping[str, Any]]) -> str:
    """A short prompt section: each initiative, then each task with its surfaces; a new file reads `(added)`.

    The rows are already filtered by `open_rows`.
    """
    blocks = [
        "\n".join(
            [
                f"{row['id']}: {row.get('title', '')}",
                *(
                    f"  - {t['id']}: " + (", ".join(_surface_line(s) for s in t.get("surfaces") or []) or "no surfaces")
                    for t in row["tasks"]
                ),
            ]
        )
        for row in rows
    ]
    return "Other open initiatives (work in flight, not yet landed):\n" + "\n".join(blocks) if blocks else ""


def _surface_line(surface: Any) -> str:
    text = str(surface)
    return f"{_path(text)} (added)" if text.endswith(_NEW) else text


def deterministic_needs(
    tasks: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]], own_initiative: Any
) -> list[dict[str, Any]]:
    """New task dicts; a task naming a file another open initiative adds gains that initiative's task as a need.

    Never an edge on a task of `own_initiative` (by row id or task-id prefix) or of this plan, never a duplicate.
    The rows are already filtered by `open_rows`.
    """
    own = str(own_initiative or "")
    plan_ids = {str(t["id"]) for t in tasks}
    adders = [
        (_path(s), str(ft["id"]))
        for row in rows
        if not own or str(row["id"]) != own
        for ft in row["tasks"]
        if str(ft["id"]) not in plan_ids and not (own and str(ft["id"]).startswith(f"{own}-"))
        for s in ft.get("surfaces") or []
        if str(s).endswith(_NEW)
    ]

    def added(task: Mapping[str, Any]) -> list[str]:
        have = list(task.get("needs") or [])
        paths = {_path(s) for s in task.get("surfaces") or []}
        found = [fid for path, fid in adders if path in paths]
        return [n for i, n in enumerate(found) if n not in have and n not in found[:i]]

    return [dict(t, needs=[*(t.get("needs") or []), *added(t)]) for t in tasks]
