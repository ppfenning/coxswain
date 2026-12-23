"""Approved task records dropped without a quarantine (`docs/design/triage.md` §3)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from agent_tools import land_manual
from agent_tools.base_branch import DEFAULT_BASE
from agent_tools.land import approved_reason as land_approved


def _scoped_item(record: dict, candidates: list[dict]) -> dict | None:
    """The one item this record's task names. A task id repeats across
    initiatives and across phases of the same initiative, so a
    `candidates` list with more than one entry resolves only when the
    record's own `initiative` and `phase` narrow it to one. A task moved to
    another phase after the record was written matches no phase, and
    resolves when its initiative alone leaves one item. Otherwise this comes
    back `None` rather than guessing which item is meant."""
    initiative = record.get("initiative")
    phase = record.get("phase")
    in_initiative = [c for c in candidates if initiative is None or c.get("initiative") == initiative]
    scoped = [c for c in in_initiative if phase is None or c.get("phase") == phase]
    if len(scoped) == 1:
        return scoped[0]
    return in_initiative[0] if not scoped and len(in_initiative) == 1 else None


# A record quarantined after its approval for one of these causes holds work that was judged wrong (its full
# checks failed, or its ticket forbade what the change needed); the chair re-grounds the ticket and relaunches
# it, so the old approval is not stranded work. A harness cause keeps its approval: rescue lands that patch.
SUPERSEDING_CAUSES = frozenset({"code", "ticket"})


def _approved_and_unlanded(record: dict) -> bool:
    """The land's own approval rule, so a unanimously approved record (no arbiter ran) counts too, less a
    record whose approval a later code or ticket quarantine superseded."""
    return (
        land_approved(record) is None
        and not record.get("landed")
        and record.get("cause") not in SUPERSEDING_CAUSES
    )


def _repo_of(record: dict, item: dict | None) -> str | None:
    """The record's own repo, else its resolved item's."""
    return record.get("repo") or (item.get("repo") if item else None)


def _remedy(record: dict, item: dict | None, base_of: Callable[[str], str] | None = None,
            manual_of: Callable[[str], bool] | None = None) -> str | None:
    """The exact `cox runs land` line, or `None` when no repo path can be
    resolved — a line that looks runnable and is not is worse than none.
    `base_of` names the repo's integration branch; one other than `main` is pinned with `--base`.
    `manual_of` reports a `land: manual` repo, whose remedy says the human merges the PR."""
    repo = _repo_of(record, item)
    if not repo:
        return None
    if manual_of is not None and manual_of(repo):
        return land_manual.REMEDY
    base = base_of(repo) if base_of else DEFAULT_BASE
    pin = "" if base == DEFAULT_BASE else f" --base {base}"
    return f"cox runs land {record.get('run')} --task {record.get('task')} --repo {repo}{pin}"


def _row(record: dict, item: dict | None, base_of: Callable[[str], str] | None = None,
         manual_of: Callable[[str], bool] | None = None) -> dict:
    repo = _repo_of(record, item)
    return {
        "run": record.get("run"), "task": record.get("task"), "phase": record.get("phase"),
        "branch": record.get("branch"), "remedy": _remedy(record, item, base_of, manual_of),
        "expected": bool(repo and manual_of is not None and manual_of(repo)),
    }


_LIVE_STATES = frozenset({"ready", "approved"})


def was_rebuilt(record: Mapping[str, Any], item: Mapping[str, Any] | None) -> bool:
    """True when a `route edit --rebuild` listed this record's run in the item's `rebuilt_from`, whatever the item's state now."""
    return bool(item) and record.get("run") in (item.get("rebuilt_from") or [])


def awaiting_rebuild(item: Mapping[str, Any] | None) -> bool:
    """True for a ready item a land conflict sent back: the relaunch rebuilds it, nothing is stranded."""
    return bool(item) and item.get("state") == "ready" and bool(item.get("land_conflict"))


def _live_pairs(records: list[dict], items: list[dict]) -> list[tuple[dict, dict | None]]:
    """Approved, unlanded records paired with their resolved item. A record
    whose task names no item is left out; one whose item is ambiguous is
    kept with `None`; one whose item is not live or awaits a rebuild is left out."""
    by_id: dict[str, list[dict]] = {}
    for item in items:
        by_id.setdefault(item.get("id"), []).append(item)
    pairs = []
    for record in records:
        if not _approved_and_unlanded(record):
            continue
        candidates = by_id.get(record.get("task"), [])
        if not candidates:
            continue
        item = _scoped_item(record, candidates)
        if item is not None and (item.get("state") not in _LIVE_STATES or was_rebuilt(record, item) or awaiting_rebuild(item)):
            continue
        pairs.append((record, item))
    return pairs


def _missing(record: dict, repo_exists: Callable[[str], bool]) -> bool:
    """True when the record's own non-empty `repo` fails `repo_exists`."""
    repo = record.get("repo")
    return bool(repo) and not repo_exists(repo)


def _carried(record: dict, item: dict | None, branch_exists: Callable[[str, str], bool],
             phase_branches: Collection[str] = (), ticket_branches: Collection[str] = ()) -> bool:
    """True when the record's `branch` is a phase branch that `branch_exists` reports present in the resolved repo.
    A branch in `phase_branches` is one; a branch in `ticket_branches` is task-scoped and never carried; any other
    is one by the old text rule, `epic/<init>/<phase>` with no `--`, as in `cleanup.plan_cleanup`."""
    branch = record.get("branch")
    repo = record.get("repo") or (item.get("repo") if item else None)
    if not branch or not repo or branch in ticket_branches:
        return False
    named = branch in phase_branches or (branch.startswith("epic/") and "--" not in branch)
    return named and branch_exists(repo, branch)


def missing_from_phase_branch(item: Mapping[str, Any], on_phase_branch: Callable[[Mapping[str, Any]], bool]) -> bool:
    """True for an `approved` item not marked merged, with no `live_run`, whose commit `on_phase_branch` says is absent.

    A rebuilt item (`rebuilt_from` set) and a ready item awaiting a rebuild are not stranded."""
    return (
        item.get("state") == "approved"
        and not item.get("merged")
        and not item.get("live_run")
        and not item.get("rebuilt_from")
        and not awaiting_rebuild(item)
        and not on_phase_branch(item)
    )


def reground_row(item: Mapping[str, Any]) -> dict[str, Any]:
    """The row for an approved item whose commit never reached its phase branch: no record, so no `cox runs land` line."""
    branch = f"epic/{item.get('initiative')}/{item.get('phase')}"
    return {
        "run": None, "task": item.get("id"), "phase": item.get("phase"), "branch": branch,
        "remedy": f"re-ground ticket {item.get('id')} and relaunch it: no approved commit is on {branch}",
        "expected": False,
    }


def stranded(records: Sequence[Mapping[str, Any]], items: list[dict[str, Any]],
             repo_exists: Callable[[str], bool] | None = None,
             branch_exists: Callable[[str, str], bool] | None = None,
             base_of: Callable[[str], str] | None = None,
             manual_of: Callable[[str], bool] | None = None,
             on_phase_branch: Callable[[Mapping[str, Any]], bool] | None = None,
             phase_branches: Collection[str] = (), ticket_branches: Collection[str] = ()) -> list[dict[str, Any]]:
    """Rows for approved, unlanded records whose matching item is `ready`
    or `approved`. `items` are expected to carry a resolved `repo` (the edge
    reads it from the initiative's own frontmatter, since a work item's
    `id`/`initiative` name a ticket, not a filesystem path). A record
    whose task id does not resolve to one item under its own initiative
    and phase is still reported, with `remedy` left `None` rather than
    matched against a foreign item's state or repo. `repo_exists` is
    injected; `None` treats every repo as present, and a record with no
    `repo` is never skipped for a missing one. `branch_exists` is injected
    too; when given, a record on a bare phase branch it reports as still
    present is skipped as not stranded but waiting on its phase's carried
    branch under the one-merge-per-phase relaunch rule, while `None`, any
    task-scoped branch, and a record with no resolvable repo behave exactly
    as before. `base_of` is injected too: it names a repo's integration branch for the remedy's `--base`.
    `manual_of` is injected too: a `land: manual` repo's remedy is `land_manual.REMEDY`, not a `cox runs land` line.
    `on_phase_branch` is injected too: an approved item it reports absent from its phase branch gets a re-ground row,
    unless an approved, unlanded record already names its task; `None` adds none.
    `phase_branches` and `ticket_branches` are the names the runs recorded: the first are carried phase branches
    whatever their text, the second are task-scoped; a branch in neither keeps the `epic/...` text rule."""
    pairs = _live_pairs(records, items)
    rows = [_row(record, item, base_of, manual_of) for record, item in pairs
            if (repo_exists is None or not _missing(record, repo_exists))
            and (branch_exists is None or not _carried(record, item, branch_exists, phase_branches, ticket_branches))]
    if on_phase_branch is None:
        return rows
    reported = {record.get("task") for record, _ in pairs}
    return rows + [reground_row(item) for item in items
                   if item.get("id") not in reported and missing_from_phase_branch(item, on_phase_branch)]


_APPROVED_PREFIX = "approved but not landed:"


def _task_and_remedy(line: str) -> tuple[str, str | None] | None:
    """Task id and remedy text of an `approved but not landed: <task> — <remedy>` line; the remedy is `None` when the line carries none, and the whole result is `None` for any other line."""
    if not line.startswith(_APPROVED_PREFIX):
        return None
    task, dash, remedy = line[len(_APPROVED_PREFIX):].partition("—")
    task, remedy = task.strip(), remedy.strip()
    return (task, (remedy or None) if dash else None) if task else None


def stranded_from_log(run: str, approved_lines: list[str], items: list[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """Rows for a run log's approved-but-not-landed lines. A line yields a row only when its task id names exactly one item in `repo` and that item is `ready` or `approved`; the remedy is the line's own text, `branch` is `None` and `expected` is `False`: the caller knows the repo's landing mode."""
    in_repo = [item for item in items if item.get("repo") == repo]
    parsed = [p for p in map(_task_and_remedy, approved_lines) if p is not None]
    matches = [(task, remedy, [i for i in in_repo if i.get("id") == task]) for task, remedy in parsed]
    return [
        {"run": run, "task": task, "phase": found[0].get("phase"), "branch": None, "remedy": remedy, "expected": False}
        for task, remedy, found in matches
        if len(found) == 1 and found[0].get("state") in _LIVE_STATES
    ]


def missing_repos(records: list[dict[str, Any]], items: list[dict[str, Any]],
                  repo_exists: Callable[[str], bool]) -> list[str]:
    """Sorted, de-duplicated repo paths of records `stranded` skips because
    the repo is missing. A record with a non-live item is not counted."""
    return sorted({record["repo"] for record, _ in _live_pairs(records, items)
                   if _missing(record, repo_exists)})
