"""`route retire` core: end a launched initiative the operator gives up on, keeping its branches, tickets and files.

`plan` is pure: from the initiative's task rows, phase-queue rows, live runs, landing record and land item it returns
the writes, or why not. `retire` is the edge: it reads those from the store, plans, and applies the writes in one
transaction. Unlike `route remove` it accepts quarantined, approved and ready tasks: an initiative stuck that way is
the case it exists for."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from agent_tools import route_guard
from core import landing_record as lr
from harness import landing_store, store_api, store_phases
from harness.store_dialect import Connection

OPEN_PHASE_STATES = ("waiting", "ready")


@dataclass(frozen=True)
class Plan:
    """The writes of one retire: the phases whose rows finish `retired`, the land item dropped (None when there is no
    queued one), the queued phase merges dropped, and the record as it is written."""

    initiative: str
    phases: tuple[str, ...]
    land: str | None
    merges: tuple[str, ...]
    record: lr.LandingRecord
    reason: str


def plan(
    initiative: str, tasks: Sequence[Mapping[str, object]], phase_rows: Sequence[Mapping[str, object]],
    live_runs: Collection[str], record: lr.LandingRecord | None, land: Mapping[str, object] | None,
    reason: str, by: str, at: str, merges: Sequence[Mapping[str, object]] = (),
) -> Plan | route_guard.Refusal:
    """Pure. `phase_rows`, `land` and `merges` (its phase-merge items) are the initiative's own; `at` is the record's
    time stamp."""
    if not reason.strip():
        return route_guard.Refusal("reason", initiative, "a retire needs a reason")
    if not tasks and record is None:
        return route_guard.Refusal("unknown", initiative, f"no initiative named {initiative}")
    for run in sorted(live_runs):
        return route_guard.Refusal("live_run", run, f"run {run} is live on this initiative; stop it first with: cox runs stop {run}")
    for row in phase_rows:
        if row.get("state") == "claimed":
            phase = str(row.get("phase"))
            return route_guard.Refusal("claimed", phase, f"phase {phase} is claimed by {row.get('claimed_by')}; let its lane finish first")
    if land is not None and land.get("state") == "claimed":
        return route_guard.Refusal("claimed", str(land.get("id")), "the lander holds its land item; try again once it lets go")
    for merge in merges:
        if merge.get("state") == "claimed":
            return route_guard.Refusal("claimed", str(merge.get("id")), "a lane holds its phase merge; try again once it lets go")
    if record is None:
        return route_guard.Refusal("no_record", initiative, f"{initiative} has no landing record: nothing launched it; use cox route remove")
    stored = str(record.get("state") or "building")
    # `initiative_move_allowed` accepts a move to the same state, so a retired record needs its own refusal.
    if stored == "retired" or not lr.initiative_move_allowed(stored, "retired"):
        return route_guard.Refusal("state", initiative, f"{initiative} is {stored}, which cannot be retired")
    said = " ".join(reason.split())
    return Plan(
        initiative,
        tuple(str(r.get("phase")) for r in phase_rows if r.get("state") in OPEN_PHASE_STATES),
        str(land["id"]) if land is not None and land.get("state") == "queued" else None,
        tuple(str(m["id"]) for m in merges if m.get("state") == "queued"),
        lr.with_state(record, "retired", at, retired={"reason": said, "by": by, "at": at}),
        f"retired by {by}: {said}",
    )


def plan_lines(found: Plan) -> list[str]:
    """Pure. What a retire does, one line each."""
    return [
        *(f"finish phase {phase} as retired" for phase in found.phases),
        *([f"drop land item {found.land}"] if found.land else []),
        *(f"drop phase merge item {item}" for item in found.merges),
        f"record {found.initiative} retired: {found.reason}",
        f"keep {found.record.get('branch') or 'its branch'}, its phase branches, tickets and work files",
    ]


def retire(
    conn: Connection, initiative: str, reason: str, by: str, at: str, tasks: Sequence[Mapping[str, object]],
    live_runs: Collection[str], *, dry_run: bool = False,
) -> int:
    """Edge. Read, plan and write in one transaction, so a lane or the lander that moves meanwhile is planned against.
    Exit 0 done, 2 refused with nothing written."""
    with conn.transaction():
        found = landing_store.read_record(conn, initiative)
        if isinstance(found, lr.Unreadable):
            return _refuse(f"the landing record of {initiative} cannot be read: {found.why}")
        rows = [r for r in store_phases.list_rows(conn) if r.get("initiative") == initiative]
        land = landing_store.get_item(conn, landing_store.item_id(landing_store.INITIATIVE_LAND, initiative))
        merges = [i for i in landing_store.list_items(conn)
                  if i["initiative"] == initiative and i["kind"] == landing_store.PHASE_MERGE]
        planned = plan(initiative, tasks, rows, live_runs, found, land, reason, by, at, merges)
        if isinstance(planned, route_guard.Refusal):
            return _refuse(planned.reason)
        for line in plan_lines(planned):
            print(f"retire: {'would ' if dry_run else ''}{line}")
        if dry_run:
            return route_guard.DONE
        store_api.phase_changes_on(
            conn, [{"op": "retire", "initiative": initiative, "phase": phase, "reason": planned.reason} for phase in planned.phases], by,
        )
        if planned.land is not None:
            landing_store.finish_removed(conn, planned.land, now=at, reason=planned.reason, end="done", take_lapsed=False)
        for item in planned.merges:
            landing_store.finish_removed(conn, item, now=at, reason=planned.reason, end="done", take_lapsed=False)
        landing_store.put_record(conn, planned.record)
    print(f"retire: {initiative} retired")
    return route_guard.DONE


def _refuse(reason: str) -> int:
    print(f"retire: refused: {reason}")
    return route_guard.REFUSED
