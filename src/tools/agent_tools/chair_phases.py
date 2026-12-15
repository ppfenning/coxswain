"""Which phases of one initiative can start a lane now, and with which ready tasks."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import cast

from agent_tools import route

Row = Mapping[str, object]


def _needs(item: Row) -> list[object]:
    """The ids a row needs, iterated as the row holds them; an absent or empty value is none, and one that is not
    iterable raises TypeError, as `chair_read_dag._needs_of` does. Never read as none: a need dropped is a task launched
    before its dependency."""
    raw: object = item.get("needs") or []
    if not isinstance(raw, Iterable):
        raise TypeError(f"'{type(raw).__name__}' object is not iterable")
    return list(cast(Iterable[object], raw))


def _without_dropped(items: Sequence[Row], foreign_states: Mapping[str, str] | None) -> list[dict[str, object]]:
    """Copies of `items` whose needs lack every dropped task, in `items` or in `foreign_states`; other needs keep order.

    A dropped task never lands, so a need on it could never be met."""
    dropped = {str(item["id"]) for item in items if item.get("state") == "dropped"} | {
        task for task, state in (foreign_states or {}).items() if state == "dropped"
    }
    return [{**item, "needs": [need for need in _needs(item) if str(need) not in dropped]} for item in items]


def _phase_parents(items: Sequence[Row]) -> dict[str, set[str]]:
    """Phase B has parent A when a task in B needs a task in A that is not done; a done need adds none.

    Mirrors `phase_parents` in the graphs harness, which this package does not import.
    """
    phase_of = {str(item["id"]): str(item.get("phase") or "") for item in items}
    state_of = {str(item["id"]): item.get("state") for item in items}
    edges = [
        (str(item.get("phase") or ""), phase_of.get(str(need)))
        for item in items
        for need in _needs(item)
        if state_of.get(str(need)) != "done"
    ]
    return {
        phase: {there for here, there in edges if here == phase and there and there != phase}
        for phase in phase_of.values()
        if phase
    }


def states_by_id(items: Sequence[Row]) -> dict[str, str]:
    """Task id to state, as strings, for every row given."""
    return {str(item["id"]): str(item.get("state")) for item in items}


def launchable_phases(
    items: Sequence[Row], land_at: str, foreign_states: Mapping[str, str] | None = None
) -> dict[str, list[str]]:
    """Phase id to its ready task ids, for phases whose parent tasks are all met under `land_at`.

    At `initiative` a parent phase is met only once it is merged into the initiative branch, whole: every task of it
    done, dropped, or approved with the merged flag. A need inside the task's own phase is met as before.

    `items` are the rows of one initiative (`id`, `phase`, `state`, `merged`, `needs`). A ready task counts only when
    its own needs are met; a need naming no row is unmet without `foreign_states`. With it (task id to state, for every
    task of the store) the need is met once that task is done, or has no row left. A need on a dropped task is left out
    of the needs, so it holds nothing back. Phases keep their first-appearance order.
    """
    from core.landing import is_initiative  # lazy: core sits beside agent_tools in one venv

    items = _without_dropped(items, foreign_states)
    by_id = {str(item["id"]): item for item in items}
    parents = _phase_parents(items)
    whole_parents = is_initiative(land_at)

    def met(item: Row) -> bool:
        return route.is_met_need(item, land_at=land_at)

    def on_initiative_branch(item: Row) -> bool:
        """At `initiative`, work of another phase is there to build on only once that phase merged into the initiative
        branch: the item is done or dropped, or approved with the merged flag (which the landing record sets)."""
        return item.get("state") in ("done", "dropped") or (item.get("state") == "approved" and bool(item.get("merged")))

    def parents_met(phase: str) -> bool:
        there = on_initiative_branch if whole_parents else met
        return all(there(item) for item in items if str(item.get("phase") or "") in parents[phase])

    def needs_met(item: Row) -> bool:
        def one(need: Row) -> bool:
            same_phase = str(need.get("phase") or "") == str(item.get("phase") or "")
            return met(need) if same_phase or not whole_parents else on_initiative_branch(need)

        def met_need(need: object) -> bool:
            if str(need) in by_id:
                return one(by_id[str(need)])
            if foreign_states is None:
                return False
            # `foreign_states` holds every task row of the store, so an id missing from it has no row left (archived
            # or purged after landing): it reads as done, not as a need that can never be met. A dropped task never
            # reaches here: `_without_dropped` took it out of the needs. `done` is the state the chair sets once the
            # task's phase went through the landing path; this reads that state and does not check which branch holds the code.
            return foreign_states.get(str(need), "done") == "done"

        return all(met_need(need) for need in _needs(item))

    launchable = {
        phase: [
            str(item["id"])
            for item in items
            if str(item.get("phase") or "") == phase and item.get("state") == "ready" and needs_met(item)
        ]
        for phase in parents
        if parents_met(phase)
    }
    return {phase: ids for phase, ids in launchable.items() if ids}
