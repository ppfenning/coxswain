"""A retired initiative: the record holds it, `initiative_state` reads it, the lander never works it, and
`cox lander status` lists it apart from the blocked ones."""
from __future__ import annotations

from pathlib import Path

from agent_tools import lander, lander_cli
from core import landing_record as lr
from harness import landing_store as ls
from tests.test_lander import World, task

NOW = "2026-12-03T12:00:00Z"
RETIRED = {"reason": "superseded by a rewrite", "by": "operator", "at": "2026-12-03T11:00:00Z"}
QUARANTINED = [task("a", "p1", "quarantined")]


def _record(state: str, **extra: object) -> lr.LandingRecord:
    return lr.record_from_store({"initiative": "i", "state": state, "branch": "init/i", "parent": "main",
                                 "phases": {"p1": {"state": "blocked"}}, **extra})


def test_a_retired_record_reads_retired_over_a_quarantined_task() -> None:
    assert lr.initiative_state(_record("retired", retired=RETIRED), QUARANTINED) == "retired"
    assert lr.initiative_state(_record("retired"), []) == "retired"


def test_a_blocked_record_still_reads_blocked() -> None:
    assert lr.initiative_state(_record("blocked"), QUARANTINED) == "blocked"
    assert lr.phase_states(_record("blocked"), QUARANTINED) == {"p1": "blocked"}


def test_retired_is_terminal_and_reachable_from_the_stuck_states() -> None:
    for old in ("building", "assembled", "conflicted", "blocked"):
        assert lr.initiative_move_allowed(old, "retired")
    assert not lr.initiative_move_allowed("retired", "building")
    assert not lr.initiative_move_allowed("landed", "retired")
    assert "retired" in lr.INITIATIVE_STATES


def test_the_record_shape_carries_the_retirement() -> None:
    record = lr.record_from_store({"initiative": "i", "state": "retired", "retired": RETIRED})
    assert record["retired"] == RETIRED


def test_the_lander_does_not_work_a_retired_record_but_still_works_a_blocked_one() -> None:
    assert not lander.live(_record("retired"))
    assert lander.live(_record("blocked"))
    assert not lander.live(_record("landed"))


def test_sweep_queues_nothing_and_applies_no_policy_to_a_retired_initiative(tmp_path: Path) -> None:
    world = World(tmp_path, cartridge={"landing_areas": {"on_blocked": "split"}})
    world.start("i", [task("a", "p1", "quarantined")])
    ls.put_record(world.conn, {**world.record("i"), "state": "retired", "retired": RETIRED,
                               "phases": {"p1": {"state": "blocked"}}})
    assert lander.sweep(world.ports) == []
    assert ls.list_items(world.conn) == []
    assert world.notes == [] and world.splits == [] and world.rectified == []
    assert world.record("i")["state"] == "retired"


def test_without_retired_leaves_the_items_of_every_initiative_but_a_retired_one() -> None:
    items = [{"initiative": "i", "kind": "phase_merge"}, {"initiative": "j", "kind": "phase_merge"}]
    records = [_record("retired", retired=RETIRED), {**_record("blocked"), "initiative": "j"}]
    assert lander.without_retired(items, records) == [items[1]]
    assert lander.without_retired(items, []) == items


def test_a_pass_plans_no_lane_for_a_phase_merge_queued_after_a_retire(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.start("i", [task("a", "p1", "approved")])
    ls.put_record(world.conn, {**world.record("i"), "state": "retired", "retired": RETIRED})
    ls.enqueue(world.conn, ls.PHASE_MERGE, "i", repo="", now=NOW, phase="p1")
    assert [i["initiative"] for i in ls.claimable(ls.list_items(world.conn), NOW)] == ["i"]
    assert lander.plan_pass(world.ports) == []


def test_status_lists_a_retired_initiative_apart_from_the_live_ones() -> None:
    records = [_record("retired", retired=RETIRED), {**_record("blocked"), "initiative": "j"}]
    status = lander_cli.status_rows(records, [], {"i": QUARANTINED, "j": QUARANTINED}, NOW)
    assert [row["initiative"] for row in status["initiatives"]] == ["j"]
    assert status["initiatives"][0]["state"] == "blocked"
    assert status["retired"] == [{"initiative": "i", "branch": "init/i", "parent": "main", **RETIRED}]


def test_status_lines_print_the_reason_and_stay_honest_when_only_retired_remain() -> None:
    status = lander_cli.status_rows([_record("retired", retired=RETIRED)], [], {"i": QUARANTINED}, NOW)
    assert lander_cli.status_lines(status) == [
        "no initiative is in flight",
        "retired:",
        "  i on init/i -> main: superseded by a rewrite (by operator at 2026-12-03T11:00:00Z)",
        "",
        "the land queue is empty",
    ]


def test_a_status_with_nothing_retired_prints_no_retired_section() -> None:
    status = lander_cli.status_rows([], [], {}, NOW)
    assert status["retired"] == []
    assert "retired:" not in lander_cli.status_lines(status)
