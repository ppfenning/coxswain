"""Edge over draft_state: read a draft initiative's files, apply an approve or decline plan, mirror it to the work store."""

import getpass
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_tools import run_store, store_cli
from agent_tools.draft_state import Plan, Refusal, _field, _rewrite, plan_approve, plan_decline

REFUSED, STORE_STOPPED = 2, 1


@dataclass(frozen=True)
class Store:
    mode: str  # work_state.work_state_mode: "store" or "files"; "files" never touches the other two fields
    rows: Callable[[str], list[dict]]  # the work_items rows of one initiative
    set_state: Callable[..., Any]  # (initiative, task, state, by, expected) -> store_cli.SetStateResult
    # Store mode only; None leaves the phase queue alone (the decompose withdrawal builds a Store without them).
    queue_plan: Callable[[str], tuple[list[str], list[tuple[str, str]]]] | None = None  # initiative -> (ids to finish, (id, worker) live claims)
    finish_queue: Callable[[str, str, str], int] | None = None  # (initiative, reason, by) -> rows finished


def store_stop(task: str, result: store_cli.SetStateResult) -> str | None:
    """None to continue, else the reason to stop, naming the task. Not-available stops: a compare-and-set that could not run proves nothing."""
    if isinstance(result, store_cli.StateSet):
        return None
    if isinstance(result, store_cli.StateRefused):
        return f"store refused {task}: it is no longer todo (now {result.current!r})" if result.current else f"store refused {task}: {result.detail}"
    if isinstance(result, store_cli.Failed):
        return f"store set-state failed for {task}: exit {result.code}: {result.detail}"
    return f"store not available; {task} was not set"


def _now() -> datetime:
    return datetime.now(UTC)


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")  # bytes, so a CRLF file keeps its line endings


def _load(work_dir: Path, initiative: str) -> tuple[Path, dict[str, Path]] | Refusal:
    """The initiative file and its tickets by task id. Tickets sit at <initiative>/<phase>/<task>.md."""
    root = work_dir / initiative
    if Path(initiative).name != initiative or not (root / "initiative.md").is_file():
        return Refusal(f"no initiative.md at {root / 'initiative.md'}")
    found = sorted(p for p in root.glob("*/*.md") if p.name != "initiative.md")
    paths = {p.stem: p for p in found}
    if len(paths) != len(found):
        return Refusal(f"two tickets in {initiative} share a task id")
    return root / "initiative.md", paths


def _mirror(verb: str, initiative: str, plan: Plan, by: str, store: Store) -> int:
    """Under `store`, move each planned task's row `--expect` its old state. A task with no row is skipped; the first stop ends it."""
    if store.mode != "store":
        return 0
    rows = store.rows(initiative)
    for task, was, to in plan.moves:
        if run_store.task_state(rows, initiative, task) is None:
            print(f"{verb}: store has no row for {task}; skipped")
            continue
        stop = store_stop(task, store.set_state(initiative, task, to, by, was))
        if stop is not None:
            print(f"{verb}: {stop}. Files already written stay written; the store and the files now disagree.")
            return STORE_STOPPED
    return 0


def _refuse(verb: str, refusal: Refusal) -> int:
    print(f"{verb}: refused: {refusal.reason}")
    return REFUSED


def held_by(live: list[tuple[str, str]]) -> str:
    """Pure. The refusal text for live phase-queue claims, naming each holding worker."""
    held = ", ".join(f"{worker} holds {ident}" for ident, worker in live)
    return f"the phase queue is claimed ({held}); wait for the claim to end, then remove again"


def _queue_plan(store: Store, initiative: str, reason: str | None) -> tuple[list[str], list[tuple[str, str]]]:
    """Edge. The phase-queue rows a removal or decline would finish, and the live claims that stop it. Empty off the store."""
    if reason is None or store.mode != "store" or store.queue_plan is None:
        return [], []
    return store.queue_plan(initiative)


def finish_outcome(verb: str, initiative: str, finished: int, planned: int) -> tuple[int, str]:
    """Pure. The exit code and message once the store finished `finished` of `planned` rows: STORE_STOPPED when a worker claimed one meanwhile."""
    line = f"{verb}: {initiative}: finished {finished} phase-queue row(s) as removed"
    if finished >= planned:
        return 0, line
    claimed = f"{verb}: {initiative}: {planned - finished} phase-queue row(s) were claimed before they could be finished; the claim stays live and its tasks are dropped."
    return STORE_STOPPED, f"{line}\n{claimed}"


def rerun_plan(initiative_text: str, refusal: Refusal) -> Plan | None:
    """Pure. A plan that moves nothing when the refusal says an already declined initiative has nothing left to drop, else None."""
    nothing_left = refusal.reason in ("no todo ticket to decline", "initiative is not a draft")
    return Plan(initiative_text, {}, ()) if nothing_left and _field(initiative_text, "declined_by") else None


def _finish_queue(verb: str, initiative: str, by: str, store: Store, reason: str | None, planned: int) -> int:
    """Edge. Finish the initiative's unheld rows. Exit 0 when every row planned finished, STORE_STOPPED when a worker claimed one in between."""
    if reason is None or store.mode != "store" or store.finish_queue is None:
        return 0
    code, message = finish_outcome(verb, initiative, store.finish_queue(initiative, reason, by), planned)
    print(message)
    return code


def _run(
    verb: str, work_dir: Path, initiative: str, by: str, store: Store, plan_of: Callable[[str, Mapping[str, str]], Plan | Refusal],
    *, dry_run: bool = False, queue_reason: str | None = None,
) -> int:
    loaded = _load(work_dir, initiative)
    if isinstance(loaded, Refusal):
        return _refuse(verb, loaded)
    initiative_path, paths = loaded
    initiative_text = _read(initiative_path)
    plan = plan_of(initiative_text, {task: _read(path) for task, path in paths.items()})
    if isinstance(plan, Refusal):
        again = rerun_plan(initiative_text, plan) if queue_reason is not None else None
        if again is None:
            return _refuse(verb, plan)
        plan = again
    unclaimed, live = _queue_plan(store, initiative, queue_reason)
    if live:
        return _refuse(verb, Refusal(held_by(live)))
    moved = ", ".join(f"{task} {was} -> {to}" for task, was, to in plan.moves) or "already declined"
    if dry_run:
        print(f"would {verb}: {initiative}: {moved}")
        if unclaimed:
            print(f"would finish {len(unclaimed)} phase-queue row(s) as removed: {', '.join(unclaimed)}")
        return 0
    for task, text in plan.tickets.items():  # tickets first: a crash leaves the draft flag set, so a rerun finishes the job
        paths[task].write_bytes(text.encode("utf-8"))
    if plan.moves:
        initiative_path.write_bytes(plan.initiative_text.encode("utf-8"))
    print(f"{verb}: {initiative}: {moved}")
    stopped = _mirror(verb, initiative, plan, by, store)
    return max(stopped, _finish_queue(verb, initiative, by, store, queue_reason, len(unclaimed)))


def approve(
    work_dir: Path, initiative: str, task_id: str | None, by: str | None, store: Store,
    *, clock: Callable[[], datetime] = _now, user: Callable[[], str] = getpass.getuser,
) -> int:
    """Edge. Exit 0 done, 2 refused with nothing written, 1 the store stopped after the files were written."""
    who, now = by or user(), clock()
    return _run("approve", work_dir, initiative, who, store, lambda text, tickets: plan_approve(text, tickets, task_id, who, now))


def decline(
    work_dir: Path, initiative: str, reason: str, by: str | None, store: Store,
    *, clock: Callable[[], datetime] = _now, user: Callable[[], str] = getpass.getuser,
) -> int:
    """Edge. Same exits as `approve`."""
    who, now = by or user(), clock()
    return _run(
        "decline", work_dir, initiative, who, store, lambda text, tickets: plan_decline(text, tickets, reason, who, now),
        queue_reason=reason,
    )


def _as_declinable(initiative_text: str, tickets: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    """The same files seen as a draft whose open tickets are all todo, so plan_decline accepts an approved initiative and its ready tickets."""
    return _rewrite(initiative_text, {"draft": "true"}), {
        task: _rewrite(text, {"state": "todo"}) if _field(text, "state") == "ready" else text for task, text in tickets.items()
    }


def _plan_remove(initiative_text: str, tickets: Mapping[str, str], reason: str, who: str, now: datetime) -> Plan | Refusal:
    view_initiative, view_tickets = _as_declinable(initiative_text, tickets)
    plan = plan_decline(view_initiative, view_tickets, reason, who, now)
    if isinstance(plan, Refusal):
        return plan
    # The view only renamed ready to todo; put the real old state back so the store's compare-and-set expects it.
    moves = tuple((task, _field(tickets[task], "state") or was, to) for task, was, to in plan.moves)
    return Plan(plan.initiative_text, plan.tickets, moves)


def remove(
    work_dir: Path, initiative: str, reason: str, by: str | None, store: Store,
    *, dry_run: bool = False, clock: Callable[[], datetime] = _now, user: Callable[[], str] = getpass.getuser,
) -> int:
    """Edge. Decline's path for a removal: drops ready tickets as well as todo ones, on an approved initiative too. `dry_run` writes nothing. Same exits as `approve`."""
    who, now = by or user(), clock()
    return _run(
        "remove", work_dir, initiative, who, store, lambda text, tickets: _plan_remove(text, tickets, reason, who, now), dry_run=dry_run,
        queue_reason=reason,
    )
