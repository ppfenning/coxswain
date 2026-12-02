"""The tools' side of `harness.decompose_ports`: the store and route calls a decompose run makes, built here.

`shell.py` is the composition root. It passes `decompose_ports()` to `harness.cli.main`, so the harness never
imports this package.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from agent_tools import draft_apply, follow_up_intake, route, run_store, store_cli
from harness.decompose_ports import DecomposePorts


def write_task(runs_dir: Path, path: Path, parts: tuple[str, ...], text: str) -> int:
    """Edge: `route file`'s own writer. The store row first, the file second, then the export baseline."""
    return route.write_filed_item(runs_dir, path, "task", parts, text)


def withdraw_tasks(runs_dir: Path, root: Path, initiative: str, rels: Sequence[str], whole: bool) -> list[str]:
    """Edge: the `rels` actually withdrawn; a file goes only after its store row is dropped, else it is named and kept.

    `whole` withdraws the initiative itself through `draft_apply.remove`, which drops every row; when that fails,
    each task is withdrawn on its own."""
    if whole and rels:
        store = draft_apply.Store(
            "store",
            lambda name: run_store.work_items(runs_dir, name),
            lambda name, task, state, by, expected: store_cli.set_state(runs_dir, name, task, state, by, expected),
        )
        work_dir = root / Path(rels[0]).parent.parent.parent
        if draft_apply.remove(work_dir, initiative, "decompose left a task missing", "decompose", store) == 0:
            for rel in rels:
                (root / rel).unlink(missing_ok=True)
            return list(rels)
    stored = {r["task_id"] for r in run_store.work_items(runs_dir, initiative)}
    done: list[str] = []
    for rel in rels:
        task = Path(rel).stem
        result = store_cli.set_state(runs_dir, initiative, task, "dropped", "decompose") if task in stored else None
        if task in stored and not isinstance(result, store_cli.StateSet):
            print(f"decompose: {task} not withdrawn: its store row was not dropped ({result})", file=sys.stderr)
            continue
        (root / rel).unlink(missing_ok=True)
        done.append(rel)
    return done


def resolve_repo(value: str, repos_root: Path, is_checkout: Callable[[Path], bool], home: str) -> str | None:
    """Pure: `route.resolve_repo`, with its refusal as None."""
    path = route.resolve_repo(value, repos_root, is_checkout, home)
    return None if isinstance(path, route.RepoRefused) else path


def open_initiative_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Pure: queue rows grouped by initiative into `{id, title, phases, tasks}`; a task is `{id, phase, state, surfaces}`.

    An initiative's title is the first task title that is not blank, since the queue holds tasks only."""
    ids = sorted({str(r["initiative"]) for r in rows if r.get("initiative")})
    return [
        {
            "id": i,
            "title": next((str(r["title"]) for r in rows if r.get("initiative") == i and r.get("title")), ""),
            "phases": sorted({str(r["phase"]) for r in rows if r.get("initiative") == i and r.get("phase")}),
            "tasks": [
                {
                    "id": str(r["task_id"]),
                    "phase": str(r.get("phase") or ""),
                    "state": str(r.get("state") or ""),
                    "surfaces": list(r.get("surfaces") or []),
                }
                for r in rows
                if r.get("initiative") == i
            ],
        }
        for i in ids
    ]


def open_initiatives(runs_dir: Path) -> list[dict[str, Any]]:
    """Edge: the store's task rows as `open_initiative_rows`; empty when the store is unavailable."""
    return open_initiative_rows(run_store.read_queue(runs_dir, kind="task"))


def decompose_ports() -> DecomposePorts:
    return DecomposePorts(
        write_task=write_task,
        # the queue rows `route edit` would see, read by the same path `route file` writes them through
        read_tasks=run_store.read_queue,
        withdraw_tasks=withdraw_tasks,
        resolve_repo=resolve_repo,
        is_checkout=route.is_git_checkout,
        file_follow_up=follow_up_intake.file_follow_up,
        open_initiatives=open_initiatives,
    )
