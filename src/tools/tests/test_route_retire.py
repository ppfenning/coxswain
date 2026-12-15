"""`cox route retire`: the pure plan from literal rows, and the edge against a real sqlite store."""
from __future__ import annotations

from pathlib import Path

import pytest

from agent_tools import lander, lander_cli, route_guard, route_retire
from core import landing_record as lr
from harness import landing_store as ls
from harness import store_phases
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

AT = "2026-12-07T12:00:00Z"
TASKS = [{"task_id": "a", "phase": "p1", "state": "quarantined"}, {"task_id": "b", "phase": "p2", "state": "ready"}]
RECORD = lr.record_from_store({"initiative": "ship", "state": "building", "branch": "init/ship", "parent": "main",
                               "phases": {"p1": {"state": "open"}}})
ROWS = [{"initiative": "ship", "phase": "p1", "state": "finished", "outcome": "quarantined"},
        {"initiative": "ship", "phase": "p2", "state": "waiting"}, {"initiative": "ship", "phase": "p3", "state": "ready"},
        {"initiative": "ship", "phase": "p4", "state": "cancelled"}]
LAND = {"id": "initiative_land:ship", "state": "queued"}


def _plan(**over: object) -> route_retire.Plan | route_guard.Refusal:
    args: dict = {"initiative": "ship", "tasks": TASKS, "phase_rows": ROWS, "live_runs": (), "record": RECORD,
                  "land": LAND, "reason": "superseded", "by": "pat", "at": AT, **over}
    return route_retire.plan(**args)


def test_a_quarantined_initiative_plans_its_waiting_and_ready_rows_its_land_and_the_record() -> None:
    found = _plan(reason="  superseded\nby a rewrite ")
    assert isinstance(found, route_retire.Plan)
    assert found.phases == ("p2", "p3")  # the finished and cancelled rows are left alone
    assert found.land == "initiative_land:ship"
    assert found.record["state"] == "retired" and found.record["updated_at"] == AT
    assert found.record["retired"] == {"reason": "superseded by a rewrite", "by": "pat", "at": AT}
    assert found.reason == "retired by pat: superseded by a rewrite"


def test_an_approved_or_ready_task_is_no_refusal_and_no_land_item_is_none() -> None:
    found = _plan(tasks=[{"task_id": "a", "phase": "p1", "state": "approved"}], land=None)
    assert isinstance(found, route_retire.Plan) and found.land is None


@pytest.mark.parametrize(("over", "kind", "says"), [
    ({"reason": "  "}, "reason", "a retire needs a reason"),
    ({"tasks": [], "record": None}, "unknown", "no initiative named ship"),
    ({"live_runs": {"ship.p2-1"}}, "live_run", "run ship.p2-1 is live on this initiative"),
    ({"phase_rows": [{"phase": "p2", "state": "claimed", "claimed_by": "w1"}]}, "claimed", "phase p2 is claimed by w1"),
    ({"land": {"id": "initiative_land:ship", "state": "claimed"}}, "claimed", "the lander holds its land item"),
    ({"merges": [{"id": "phase_merge:ship:p1", "state": "claimed"}]}, "claimed", "a lane holds its phase merge"),
    ({"record": None}, "no_record", "ship has no landing record"),
    ({"record": {**RECORD, "state": "retired"}}, "state", "ship is retired, which cannot be retired"),
    ({"record": {**RECORD, "state": "landed"}}, "state", "ship is landed, which cannot be retired"),
])
def test_a_retire_refuses(over: dict, kind: str, says: str) -> None:
    found = _plan(**over)
    assert isinstance(found, route_guard.Refusal) and found.kind == kind and found.reason.startswith(says), found


def test_only_the_queued_phase_merges_are_dropped() -> None:
    merges = [{"id": "phase_merge:ship:p1", "state": "queued"}, {"id": "phase_merge:ship:p2", "state": "done"}]
    found = _plan(merges=merges)
    assert isinstance(found, route_retire.Plan) and found.merges == ("phase_merge:ship:p1",)


def test_the_plan_lines_name_every_write_and_what_is_kept() -> None:
    found = _plan(merges=[{"id": "phase_merge:ship:p1", "state": "queued"}])
    assert isinstance(found, route_retire.Plan)
    assert route_retire.plan_lines(found) == [
        "finish phase p2 as retired", "finish phase p3 as retired", "drop land item initiative_land:ship",
        "drop phase merge item phase_merge:ship:p1",
        "record ship retired: retired by pat: superseded",
        "keep init/ship, its phase branches, tickets and work files",
    ]


def test_the_edge_writes_the_rows_the_land_and_the_record_and_a_repeat_writes_nothing(tmp_path: Path) -> None:
    conn = connect(f"sqlite:///{tmp_path / 'store.db'}")
    migrate(conn, AT, default_modules())
    ls.put_record(conn, {**RECORD, "updated_at": AT})
    store_phases.apply_changes(conn, [{"op": "insert", "initiative": "ship", "phase": p, "seq": n}
                                      for n, p in enumerate(("p1", "p2"))], "chair-loop")
    ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo="", now=AT)
    ls.enqueue(conn, ls.PHASE_MERGE, "ship", repo="", now=AT, phase="p1")

    assert route_retire.retire(conn, "ship", "superseded", "pat", AT, TASKS, (), dry_run=True) == route_guard.DONE
    assert ls.get_record(conn, "ship")["state"] == "building"  # a dry run writes nothing
    assert route_retire.retire(conn, "ship", "superseded", "pat", AT, TASKS, ()) == route_guard.DONE

    rows = {r["phase"]: (r["state"], r["outcome"]) for r in store_phases.list_rows(conn)}
    assert rows == {"p1": ("finished", "retired"), "p2": ("finished", "retired")}
    assert store_phases.claim_next(conn, "w1", [], 1) is None
    assert ls.get_item(conn, "initiative_land:ship")["state"] == "done"
    assert [i["state"] for i in ls.list_items(conn) if i["kind"] == ls.PHASE_MERGE] == ["done"]
    assert ls.claimable(ls.list_items(conn), AT) == []
    record = ls.get_record(conn, "ship")
    assert record is not None and record["retired"] == {"reason": "superseded", "by": "pat", "at": AT}
    assert not lander.live(record)
    assert [r["initiative"] for r in lander_cli.status_rows([record], [], {"ship": TASKS}, AT)["retired"]] == ["ship"]
    assert route_retire.retire(conn, "ship", "again", "pat", AT, TASKS, ()) == route_guard.REFUSED
    assert ls.get_record(conn, "ship") == record
