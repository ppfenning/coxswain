"""Clean up after a harness run: its worktrees and scratch branches, never its phase branches.

Pure planning, then one edge that runs git. Dry-run is the default; nothing is
removed unless asked. A phase branch (`epic/<initiative>/<phase>`) is what the
next run stacks on and is never touched; the task branches
(`agents/<run-id>/<task>`) and the private merge targets
(`epic/<initiative>/<phase>--<task>`) belong to a finished run and go.

Only the run's own: `owned_branches` names them from the run id and the run's
task records, so another initiative's `epic/*--*` branch is never in a plan,
and `--force` has nothing of another initiative's to widen to.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from agent_tools import bounded_run, epic
from agent_tools.chair_facts_read import run_initiative

__all__ = [
    "apply_cleanup",
    "git_branches",
    "git_worktrees",
    "live_owner",
    "owned_branches",
    "plan_cleanup",
    "recorded_branches",
    "recorded_phase_branch",
    "recorded_phase_branches",
    "recorded_ticket_branches",
    "run_records",
]


def _git(repo: Path, *args: str) -> str:
    return bounded_run.completed(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout


def git_worktrees(repo: Path) -> list[str]:
    return [line.split(" ", 1)[1] for line in _git(repo, "worktree", "list", "--porcelain").splitlines() if line.startswith("worktree ")]


def git_branches(repo: Path) -> list[str]:
    return [line.lstrip("*+ ").strip() for line in _git(repo, "branch", "--list").splitlines() if line.strip()]


def live_owner(runs_dir: Path | str, run_id: str) -> dict[str, Any] | None:
    """Edge. `{"pid", "state"}` when the run's pidfile names a process that is running or fenced, else None."""
    pidfile = Path(runs_dir) / f"{run_id}.pid"
    try:
        text = pidfile.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.isdigit():
        return None
    state = epic.run_state(int(text), pidfile)
    return {"pid": int(text), "state": state} if state in ("running", "fenced") else None


def _task_of(branch: str, ticket_tasks: Mapping[str, str] | None = None) -> str | None:
    """The task name behind a doomed branch: the recorded pairing in `ticket_tasks` first, then the third segment of
    `agents/<run>/<task>`, then the text after the last `--` of `epic/<init>/<phase>--<task>` for records naming nothing."""
    if ticket_tasks and branch in ticket_tasks:
        return ticket_tasks[branch]
    if branch.startswith("agents/") and branch.count("/") >= 2:
        return branch.split("/", 2)[2]
    if branch.startswith("epic/") and "--" in branch:
        return branch.rsplit("--", 1)[1]
    return None


def _manifest_branch(manifest: Mapping[str, Any]) -> str | None:
    """Pure: the manifest's `branch` when it is a non-empty string, else None."""
    b = manifest.get("branch")
    return b if isinstance(b, str) and b else None


def recorded_phase_branches(manifests: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """Pure: the `branch` each phase manifest of a run recorded; a manifest with none names nothing."""
    return frozenset(b for m in manifests if (b := _manifest_branch(m)))


def recorded_phase_branch(manifests: Sequence[Mapping[str, Any]], phase: str) -> str | None:
    """Pure: the `branch` the manifest of `phase` recorded, or None when no manifest of that phase names one."""
    return next((b for m in manifests if m.get("phase") == phase and (b := _manifest_branch(m))), None)


def recorded_ticket_branches(records: Sequence[Mapping[str, Any]], phase_branches: Collection[str] = ()) -> dict[str, str]:
    """Pure: ticket branch to task for each task record naming a `draft`, never a branch in `phase_branches`."""
    return {d: str(r.get("task")) for r in records
            if isinstance(d := r.get("draft"), str) and d and d not in phase_branches and r.get("task")}


def recorded_branches(manifests: Sequence[Mapping[str, Any]], records: Sequence[Mapping[str, Any]]) -> tuple[frozenset[str], dict[str, str]]:
    """Pure: the phase-branch set the manifests recorded and the ticket-branch-to-task dict the records recorded."""
    phase_branches = recorded_phase_branches(manifests)
    return phase_branches, recorded_ticket_branches(records, phase_branches)


def run_records(tasks_dir: Path) -> list[dict[str, Any]]:
    """Edge. The run's task records under `runs/<run>/tasks/<phase>/<task>.json`, each carrying the `phase` and `task`
    its path names unless the record names its own. A file that is not a JSON object is no record."""
    out = []
    for f in sorted(tasks_dir.glob("*/*.json")):
        record = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(record, dict):
            out.append({"phase": f.parent.name, "task": f.stem, **record})
    return out


def _initiative_of(run_id: str, record: Mapping[str, Any]) -> str:
    """The record's own `initiative`, else the run id's: `x-5` is `x`, as `chair_facts.run_initiative` takes it."""
    named = record.get("initiative")
    return named if isinstance(named, str) and named else run_initiative(run_id)


def owned_branches(run_id: str, records: Sequence[Mapping[str, Any]], branches: Sequence[str],
                   ticket_branches: Collection[str] = ()) -> list[str]:
    """Pure: the branches in `branches` the run `run_id` owns, in their order. Its scratch namespace
    `agents/<run_id>/...`, and for each of its task records the private merge target the record names in `draft`,
    and `epic/<initiative>/<phase>--<task>` with the record's initiative, else the run id's. Nothing else: a branch
    of another initiative, or one no record of this run names, is never the run's. `ticket_branches` are the draft
    names the records recorded (`recorded_ticket_branches`), whatever their text, and are the run's too."""
    if not run_id:
        return []
    named: set[str] = set(ticket_branches)
    for r in records:
        draft, phase, task = r.get("draft"), r.get("phase"), r.get("task")
        if isinstance(draft, str) and draft.startswith("epic/") and "--" in draft:
            named.add(draft)
        if phase and task:
            named.add(f"epic/{_initiative_of(run_id, r)}/{phase}--{task}")
    return [b for b in branches if b.startswith(f"agents/{run_id}/") or b in named]


def plan_cleanup(*, run_id: str, worktrees: Sequence[str], branches: Sequence[str], worktree_root: str,
                 records: Sequence[Mapping[str, Any]], live: dict[str, Any] | None = None,
                 phase_branches: Collection[str] = (), ticket_branches: Collection[str] = ()) -> dict[str, Any]:
    """Pure: what a run left behind, from its id and its task `records`: `owned_branches`, and nothing else.
    The recorded `phase_branches` are listed as kept, explicitly, and so is a bare `epic/<initiative>/...` branch no
    record named as a ticket branch, for a run that recorded no names.
    A `live` owner (pid and state) empties the plan and adds a `skipped` line."""
    if live is not None:
        skipped = f"skipped run {run_id}: pid {live['pid']} is {live['state']}"
        return {"run_id": run_id, "worktrees": [], "branches": [], "kept_phase_branches": [], "root": None, "skipped": skipped}
    root = str(Path(worktree_root).expanduser()) + "/" + run_id
    doomed_worktrees = [w for w in worktrees if w.startswith(root + "/") or w == root]
    doomed_branches = owned_branches(run_id, records, branches, ticket_branches)
    initiatives = {_initiative_of(run_id, r) for r in records} | {run_initiative(run_id)}
    kept = [b for b in branches if b in phase_branches
            or (b not in ticket_branches and "--" not in b and any(b.startswith(f"epic/{i}/") for i in initiatives))]
    return {"run_id": run_id, "worktrees": doomed_worktrees, "branches": doomed_branches, "kept_phase_branches": kept, "root": root}


def apply_cleanup(repo: Path | str, plan: dict[str, Any], *, dry_run: bool = True, landed: Sequence[str] = (),
                   dropped: Sequence[str] = (), reasons: dict[str, str] | None = None, force: bool = False,
                   ticket_tasks: Mapping[str, str] | None = None) -> list[str]:
    """The edge. Returns what was (or would be) done, one line each. A branch
    whose task is neither `landed` nor `dropped` is a draft and is kept,
    printed with its stop reason, unless `force`. The draft is the agents branch;
    a recorded task's `epic/...--<task>`, or its recorded ticket branch, is a private merge target and goes.
    `ticket_tasks` pairs a recorded ticket branch with its task, so its settled state is the task's.
    `force` reaches only the plan's branches, which are the run's own (`owned_branches`)."""
    if plan.get("skipped"):
        return [plan["skipped"]]
    repo = Path(repo)
    reasons = reasons or {}
    lines = []
    for w in plan["worktrees"]:
        lines.append(f"{'would remove' if dry_run else 'removed'} worktree {w}")
        if not dry_run:
            bounded_run.completed(["git", "-C", str(repo), "worktree", "remove", "--force", w], capture_output=True)
    if not dry_run:
        bounded_run.completed(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)
    for b in plan["branches"]:
        task = _task_of(b, ticket_tasks)
        settled = task in landed or task in dropped
        private_target = (b.startswith("epic/") or b in (ticket_tasks or {})) and task in reasons
        if not settled and not force and not private_target:
            lines.append(f"kept draft branch {b}: {reasons.get(task, 'unlanded')}")
            continue
        suffix = " (forced)" if force and not settled else ""
        lines.append(f"{'would delete' if dry_run else 'deleted'} branch {b}{suffix}")
        if not dry_run:
            bounded_run.completed(["git", "-C", str(repo), "branch", "-D", b], capture_output=True)
    root = Path(plan["root"])
    if root.exists():
        lines.append(f"{'would remove' if dry_run else 'removed'} directory {root}")
        if not dry_run:
            import shutil
            shutil.rmtree(root, ignore_errors=True)
    for b in plan["kept_phase_branches"]:
        lines.append(f"kept phase branch {b}")
    return lines
