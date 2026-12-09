"""Other open initiatives as plain data: what decompose tells the model and which foreign needs it keeps.

A row is `{id, title, tasks}`; a task row is `{id, phase, state, surfaces}`. Nothing here reads
the work store or a clock, so every function is tested with literal rows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "CROSS_NEED_CAP",
    "added_file_needs",
    "concrete_overlap_needs",
    "cross_need_line",
    "deterministic_needs",
    "foreign_need_ids",
    "open_rows",
    "render_open_initiatives",
]

CROSS_NEED_CAP = 3
_NEW = " (new)"
_CLOSED = frozenset({"done", "dropped"})
_KEPT_RANK = {"in_progress": 0, "approved": 1}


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


def _shared_file(paths: Sequence[str], candidate: Mapping[str, Any]) -> str | None:
    theirs = {_path(s) for s in candidate.get("surfaces") or []}
    return next((p for p in paths if p in theirs), None)


def concrete_overlap_needs(surfaces: Sequence[Any], candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """`{id, file}` per in_progress or approved task sharing an exact surface path, in_progress first, then by id.

    At most `CROSS_NEED_CAP`. A record with no state, or any other state, is never kept.
    `file` is the first shared path in `surfaces` order.
    """
    paths = [_path(s) for s in surfaces]
    found = [
        (_KEPT_RANK[str(c["state"])], str(c["id"]), file)
        for c in candidates
        if str(c.get("state")) in _KEPT_RANK
        for file in [_shared_file(paths, c)]
        if file is not None
    ]
    return [{"id": cid, "file": file} for _, cid, file in sorted(found, key=lambda f: f[:2])[:CROSS_NEED_CAP]]


def added_file_needs(surfaces: Sequence[Any], candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """`{id, file}` per task, in any open state, that adds a file `surfaces` names, ordered by id.

    The file is absent from a checkout until that task lands, so the edge is an ordering constraint, not an overlap.
    """
    paths = [_path(s) for s in surfaces]
    found = [
        (str(c["id"]), next((p for p in paths if f"{p}{_NEW}" in {str(s) for s in c.get("surfaces") or []}), None))
        for c in candidates
    ]
    return [{"id": cid, "file": file} for cid, file in sorted(found, key=lambda f: f[0]) if file is not None]


def cross_need_line(need: Mapping[str, str]) -> str:
    """The body line that tells a reviewer why a cross-initiative edge exists."""
    return f"Cross-initiative need: {need['id']} also changes {need['file']}."


def _surface_line(surface: Any) -> str:
    text = str(surface)
    return f"{_path(text)} (added)" if text.endswith(_NEW) else text


def deterministic_needs(tasks: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """New task dicts; a task naming a file another open initiative adds gains that initiative's task as a need.

    Never an edge on a task of this plan, never a duplicate.
    The rows are already filtered by `open_rows`, and the caller has dropped the own initiative's row by exact id.
    """
    plan_ids = {str(t["id"]) for t in tasks}
    adders = [
        (_path(s), str(ft["id"]))
        for row in rows
        for ft in row["tasks"]
        if str(ft["id"]) not in plan_ids
        for s in ft.get("surfaces") or []
        if str(s).endswith(_NEW)
    ]

    def added(task: Mapping[str, Any]) -> list[str]:
        have = list(task.get("needs") or [])
        paths = {_path(s) for s in task.get("surfaces") or []}
        found = [fid for path, fid in adders if path in paths]
        return [n for i, n in enumerate(found) if n not in have and n not in found[:i]]

    return [dict(t, needs=[*(t.get("needs") or []), *added(t)]) for t in tasks]
