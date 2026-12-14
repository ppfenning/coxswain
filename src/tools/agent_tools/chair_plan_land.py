"""Plan lands for approved tasks at `land_at` task: dependency order, one repository at a time.

An initiative that lands at `initiative` is not planned here at all: the lander owns its phases and its one pull request."""
import heapq
from collections.abc import Collection, Sequence
from datetime import datetime

from agent_tools.chair_land_backoff import suppressing
from agent_tools.chair_land_conflict import standing
from agent_tools.chair_plan_partial import partial_land_action
from agent_tools.chair_types import Action, ActionKind, ApprovedTask, Facts, InitiativeFacts
from core.landing import is_initiative


def _first_of_each_id(tasks: list[ApprovedTask]) -> list[ApprovedTask]:
    """A repeated id keeps its first occurrence, both its position and its fields."""
    first = {t["id"]: t for t in reversed(tasks)}
    return [first[i] for i in dict.fromkeys(t["id"] for t in tasks)]


def _schedule(tasks: list[ApprovedTask], landed: set[str]) -> list[ApprovedTask]:
    """The longest plan that is in dependency order with each repo's lands contiguous; ties go by input order.

    A task is left for a later tick when it needs an unknown id, sits on or behind a cycle, or needs a task that
    only becomes ready after its own repo's run is over. Whatever is planned lands, so the next tick moves on.
    """
    # Kahn's algorithm as a loop with mutation local to this function: recursion hits the limit on a long chain.
    ids = {t["id"] for t in tasks}
    repo_of = {t["id"]: t["repo"] for t in tasks}
    rank = {t["id"]: n for n, t in enumerate(tasks)}
    pending = {t["id"]: len(set(t["needs"]) - landed) for t in tasks}
    dependents: dict[str, list[str]] = {i: [] for i in ids}
    for t in tasks:
        for n in set(t["needs"]) - landed:
            if n in ids:
                dependents[n].append(t["id"])
    ready: dict[str, list[int]] = {}
    for i in ids:
        if pending[i] == 0:
            heapq.heappush(ready.setdefault(repo_of[i], []), rank[i])
    planned: list[ApprovedTask] = []
    closed: set[str | None] = set()
    current: str | None = None
    while True:
        if current is None or not ready.get(current):
            closed.add(current)
            open_repos = [(heap[0], repo) for repo, heap in ready.items() if heap and repo not in closed]
            if not open_repos:
                return planned
            current = min(open_repos)[1]
        task = tasks[heapq.heappop(ready[current])]
        planned.append(task)
        for d in dependents[task["id"]]:
            pending[d] -= 1
            if pending[d] == 0 and repo_of[d] not in closed:
                heapq.heappush(ready.setdefault(repo_of[d], []), rank[d])


def planned_tasks(approved: list[ApprovedTask], initiatives: Sequence[InitiativeFacts]) -> list[ApprovedTask]:
    """The approved tasks this tick lands, in landing order; a task `_schedule` defers is not among them."""
    landed = set[str]().union(*(i["landed"] for i in initiatives))
    return _schedule(_first_of_each_id([t for t in approved if t["phase_done"]]), landed)


def _run_suffix(run: str) -> int:
    """The integer after a run id's last '-'; a carried phase's newest run has the highest one."""
    tail = run.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else -1


def newest_run(runs: Collection[str]) -> str:
    """The one run, or the highest-suffixed of several: fetching an older run of a carried phase leaves the newest absent.

    Empty when any task's run is unknown: a remote run approves its tasks in the store while it is still running, and
    the chair learns the run only once it is fetched, so landing the phase from an older known run would leave the
    newer task's work behind. The phase waits (needs_chair `no_run`) until every run is known."""
    if "" in runs:
        return ""
    return next(iter(runs)) if len(runs) == 1 else max(runs, key=_run_suffix)


def fetch_action(run: str, repo: str, initiative: str) -> Action:
    """The fetch a remote run's branches take before anything builds on them; plan_tick stamps the epoch."""
    return {"kind": ActionKind.FETCH, "run": run, "repo": repo, "initiative": initiative, "epoch": None}


def awaiting_phases(facts: Facts) -> frozenset[tuple[str, str]]:
    """The (initiative, phase) of every task awaiting its review PR, whatever the PR's state."""
    return frozenset((r["initiative"], r["phase"]) for r in facts.get("review_prs", []))


def manual_phases(facts: Facts) -> frozenset[tuple[str, str]]:
    """The (initiative, phase) of every approved task in a `land: manual` repo: a person merges those, so none is landed."""
    return frozenset((t["initiative"], t["phase"]) for t in facts["approved"] if t.get("land_manual"))


def plan_finish(facts: Facts) -> list[Action]:
    """A finish_task per approved task of a `land: manual` repo that has a run; the executor verifies the merge on origin."""
    return [
        {"kind": ActionKind.FINISH_TASK, "initiative": t["initiative"], "phase": t["phase"], "task_id": t["id"], "repo": t["repo"], "run": t["run"], "epoch": None}
        for t in facts["approved"]
        if t.get("land_manual") and t["run"]
    ]


def _open_tasks(facts: Facts) -> frozenset[tuple[str, str]]:
    """(initiative, task id) of each approved, ready or quarantined task that its initiative has not landed."""
    landed = {i["id"]: i["landed"] for i in facts["initiatives"]}
    rows = [
        *((t["initiative"], t["id"]) for t in facts["approved"]),
        *((i["id"], t["id"]) for i in facts["initiatives"] for t in i["ready_tasks"]),
        *((q["initiative"], q["task_id"]) for q in facts["quarantines"]),
    ]
    return frozenset((i, t) for i, t in rows if t not in landed.get(i, set()))


def plan_missed_closes(facts: Facts) -> list[Action]:
    """A close_merged_task per open task a merged PR names, in PR order; a task two PRs name closes against the first."""
    prs = facts.get("merged_prs", [])
    open_tasks = sorted(_open_tasks(facts))
    # Walking the PRs last to first makes the first PR the final assignment, so it wins.
    first = {key: n for n, pr in reversed(list(enumerate(prs))) for key in open_tasks if key[1] in pr["task_ids"]}
    return [
        {"kind": ActionKind.CLOSE_MERGED_TASK, "initiative": i, "task_id": t, "pr": prs[n]["url"], "repo": prs[n]["repo"]}
        for (i, t), n in sorted(first.items(), key=lambda kv: (kv[1], kv[0]))
    ]


def lander_owned(facts: Facts) -> frozenset[tuple[str, str]]:
    """The (initiative, phase) the chair plans no land for: every phase of an initiative that lands at `initiative`.

    Those phases are merged into the initiative branch, and the initiative is landed as one pull request, by the
    lander from its own queue. The tick only reads the outcome. It waits for no steward event, and since it plans no
    land for such a phase, no launch of the initiative is ever withheld for one."""
    initiative_ids = {i["id"] for i in facts.get("initiatives", []) if is_initiative(i.get("land_at"))}
    keys = {(r["initiative"], r["phase"]) for r in facts.get("phase_tasks", [])} | {(t["initiative"], t["phase"]) for t in facts["approved"]}
    return frozenset(key for key in keys if key[0] in initiative_ids)


def _landed(row: InitiativeFacts | None) -> Collection[str]:
    return row.get("landed", ()) if row is not None else ()


def _land_at(row: InitiativeFacts | None) -> str | None:
    return row.get("land_at") if row is not None else None


def parent_waits(facts: Facts) -> dict[tuple[str, str], str]:
    """(initiative, phase) to `waiting on parent land: <phase>` for the first parent phase it needs that has not landed.

    A need in the same phase, an unknown id or a landed id waits on nothing; `land_at` ticket initiatives are exempt,
    as their phases ride in one pull request."""
    from agent_tools.land import parent_land_wait  # land.py imports this module for fetch_action

    initiatives = {i["id"]: i for i in facts["initiatives"] if "id" in i}
    phase_of: dict[tuple[str, str], str] = {
        **{(r["initiative"], tid): r["phase"] for r in facts.get("phase_tasks", []) for tid, _ in r["tasks"]},
        **{(t["initiative"], t["id"]): t["phase"] for t in facts["approved"]},
    }
    needs = {(t["initiative"], t["id"]): t["needs"] for t in facts["approved"]}
    by_phase: dict[tuple[str, str], list[str]] = {}
    for t in facts["approved"]:
        by_phase.setdefault((t["initiative"], t["phase"]), []).append(t["id"])
    waits = {
        (initiative, phase): parent_land_wait(
            ids,
            {tid: p for (i, tid), p in phase_of.items() if i == initiative},
            {tid: n for (i, tid), n in needs.items() if i == initiative},
            _landed(initiatives.get(initiative)),
        )
        for (initiative, phase), ids in by_phase.items()
        if not is_initiative(_land_at(initiatives.get(initiative)))
    }
    return {key: wait for key, wait in waits.items() if wait is not None}


def parent_held(facts: Facts) -> frozenset[tuple[str, str]]:
    """The (initiative, phase) that plan no land this tick: a parent phase they need has not landed."""
    return frozenset(parent_waits(facts))


def _land_groups(facts: Facts) -> dict[tuple[str, str], list[ApprovedTask]]:
    """The tasks this tick lands, grouped by (initiative, phase) in landing order."""
    # Awaiting phases leave before scheduling, so a task needing an awaiting task is deferred, not landed ahead of it.
    awaiting = awaiting_phases(facts) | manual_phases(facts) | lander_owned(facts) | parent_held(facts)
    tasks = planned_tasks([t for t in facts["approved"] if (t["initiative"], t["phase"]) not in awaiting], facts["initiatives"])
    groups: dict[tuple[str, str], list[ApprovedTask]] = {}
    for t in tasks:
        groups.setdefault((t["initiative"], t["phase"]), []).append(t)
    return groups


def _backing_off(facts: Facts, initiative: str, phase: str, run: str, now: datetime | None) -> bool:
    head = facts.get("land_heads", {}).get(f"{initiative}/{phase}")
    return now is not None and bool(run) and suppressing(facts.get("land_refusals", []), initiative, phase, run, now, current_head=head) is not None


def _conflict_stands(facts: Facts, initiative: str, phase: str, run: str) -> bool:
    return bool(run) and standing(facts.get("land_conflicts", []), initiative, phase, run) is not None


def _land_skipped(facts: Facts, initiative: str, phase: str, run: str, now: datetime | None) -> bool:
    """A land backing off, or one whose identical squash conflict still stands, plans nothing this tick."""
    return _backing_off(facts, initiative, phase, run, now) or _conflict_stands(facts, initiative, phase, run)


def backoff_held(facts: Facts, now: datetime | None = None) -> frozenset[str]:
    """Initiatives with a land this tick would plan but its backoff or a standing conflict suppresses; they stay held from launches."""
    return frozenset(
        initiative
        for (initiative, phase), group in _land_groups(facts).items()
        if _land_skipped(facts, initiative, phase, newest_run({t["run"] for t in group}), now)
    )


def lacks_phase_record(facts: Facts, group: list[ApprovedTask], run: str, phase: str) -> bool:
    """True when `phase_records` is known and omits `<run>:<phase>`: `cox runs land --phase` would refuse the run.

    Absent `phase_records` is unknown, never lacking. A group still to fetch is never lacking either: its record may
    arrive with the fetch, and a land_phase refused for it falls back to the task lands in the same tick."""
    records = facts.get("phase_records")
    return records is not None and f"{run}:{phase}" not in records and not any(t["needs_fetch"] for t in group)


def by_task_action(initiative: str, phase: str, repo: str, run: str, task_runs: dict[str, str]) -> Action:
    """The phase landed by task: one `cox runs land --task` per approved task, each from the run holding its record.

    It is a partial_land with nothing quarantined, so each task land backs up and restores its siblings' branches
    (a task land deletes every `agents/<run>/*` branch), and backoff, launch holds and blocking treat it as a phase land."""
    return {
        "kind": ActionKind.PARTIAL_LAND, "initiative": initiative, "phase": phase, "task_ids": list(task_runs),
        "quarantined": 0, "repo": repo, "run": run, "task_runs": task_runs,
    }


def plan_lands(facts: Facts, now: datetime | None = None) -> list[Action]:
    """A land_phase per completed phase, in `planned_tasks` order; the run it lands from is fetched first when it needs one.

    Each land_phase carries `task_runs` (approved task id -> its run), so one refused for a missing phase record lands
    its tasks one by one in the same tick. A group whose run lacks a phase record (`lacks_phase_record`) plans that
    by-task land (`by_task_action`) instead of the land_phase.

    A group whose resolved run is empty gets one needs_chair (cause `no_run`) instead: a land_phase with an empty
    run has nowhere to land from, whatever moved the task to approved.

    With `now`, a group whose (initiative, phase, run) is inside a `land_refusals` backoff window plans nothing:
    no fetch, no land_phase, no needs_chair, since perform already escalates each failed land. `backoff_held` names
    those initiatives, so the caller keeps holding them from launches as a planned land_phase would.

    A group whose (initiative, phase, run) has a `land_conflicts` entry plans nothing either: the identical squash
    conflict still stands, and the executor already recorded its needs_chair. `backoff_held` names those too.

    A `land_freeze` fact is a live freeze, already judged against the tick's clock: it plans no land_phase and no
    by-task land. Fetches and needs_chair are still planned, and so is everything else outside this function.

    A phase of an initiative that lands at `initiative` plans nothing here, whole or partial (`lander_owned`): the
    lander merges it into the initiative branch and lands the initiative. Lands are planned only at `land_at` task."""
    frozen = facts.get("land_freeze") is not None
    fetched: set[str] = set()
    actions: list[Action] = []
    for (initiative, phase), group in _land_groups(facts).items():
        repo = group[0]["repo"]
        run = newest_run({t["run"] for t in group})
        if not run:
            actions.append({"kind": ActionKind.NEEDS_CHAIR, "initiative": initiative, "cause": "no_run"})
            continue
        if _land_skipped(facts, initiative, phase, run, now):
            continue
        # The fetch follows the run the land names: fetching an older run of a carried phase leaves the land's run absent.
        if run not in fetched and any(t["needs_fetch"] and t["run"] == run for t in group):
            actions.append(fetch_action(run, repo, initiative))
            fetched.add(run)
        if frozen:
            continue
        task_runs = {t["id"]: t["run"] for t in group}
        if lacks_phase_record(facts, group, run, phase):
            actions.append(by_task_action(initiative, phase, repo, run, task_runs))
            continue
        actions.append({
            "kind": ActionKind.LAND_PHASE, "initiative": initiative, "phase": phase, "repo": repo, "run": run, "epoch": None,
            "task_runs": task_runs,
        })
    return actions + _partial_lands(facts, frozenset(_land_groups(facts)), now, frozen=frozen, fetched=fetched)


def _partial_lands(
    facts: Facts,
    whole: frozenset[tuple[str, str]],
    now: datetime | None = None,
    *,
    frozen: bool = False,
    fetched: set[str] | None = None,
) -> list[Action]:
    """A partial_land per phase with approved and quarantined tasks and nothing unfinished; awaiting phases and whole-phase lands are skipped.

    Each gains the repo, `task_runs` (approved task id -> the run holding its record, from `approved`) and `run`, the
    newest of those runs; a fetch leads it when one of its runs is remote and unfetched. A phase inside its
    `land_refusals` backoff, or with a standing `land_conflicts` entry for its run, plans nothing, as a land_phase would.
    Under an active `land_freeze` (`frozen`), needed fetches are still planned, and partial_land itself is skipped."""
    skip = whole | awaiting_phases(facts) | manual_phases(facts) | lander_owned(facts) | parent_held(facts)
    approved = {(t["initiative"], t["phase"], t["id"]): t for t in facts["approved"]}
    actions: list[Action] = []
    seen_fetched: set[str] = fetched if fetched is not None else set()
    for p in facts.get("phase_tasks", []):
        action = None if (p["initiative"], p["phase"]) in skip else partial_land_action(p["initiative"], p["phase"], p["tasks"])
        if action is None:
            continue
        if "task_ids" not in action:
            raise KeyError("task_ids")
        rows = [approved[key] for t in action["task_ids"] if (key := (p["initiative"], p["phase"], t)) in approved]
        task_runs = {t["id"]: t["run"] for t in rows}
        run = newest_run(set(task_runs.values()) - {""}) if any(task_runs.values()) else ""
        if _land_skipped(facts, p["initiative"], p["phase"], run, now):
            continue
        for t in rows:
            if t["needs_fetch"] and t["run"] and t["run"] not in seen_fetched:
                actions.append(fetch_action(t["run"], t["repo"], p["initiative"]))
                seen_fetched.add(t["run"])
        if frozen:
            continue
        repo = rows[0]["repo"] if rows else ""
        actions.append({**action, "repo": repo, "run": run, "task_runs": {t: task_runs.get(t, "") for t in action["task_ids"]}})
    return actions
