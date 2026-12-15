"""A need on a dropped task no longer blocks; the chair hears once, per initiative and need, why it went."""
from datetime import UTC, datetime

from agent_tools.chair_facts_derive import docket_by_land_at, dropped_need_keys, initiative_facts
from agent_tools.chair_facts_read import schedule_inputs_from_rows
from agent_tools.chair_plan import plan_dropped_needs, plan_tick
from agent_tools.chair_read_docket import docket_from_rows, without_dropped_needs
from tests.test_chair_plan_withhold import _facts

NOW = "2026-12-15T00:00:00Z"


def _row(task_id: str, state: str, needs: tuple[str, ...] = (), initiative: str = "a") -> dict:
    return {
        "kind": "task", "initiative": initiative, "task_id": task_id, "phase": "p1", "state": state,
        "needs": list(needs), "title": task_id, "surfaces": [], "body": "", "extra": {},
        "holder": None, "epoch": 0, "expires_at": "",
    }


def _item(task_id: str, state: str, needs: tuple[str, ...] = (), initiative: str = "a") -> dict:
    return {"id": task_id, "initiative": initiative, "phase": "p1", "state": state, "needs": list(needs), "surfaces": []}


def _initiative(**extra: object) -> dict:
    return {"id": "a", "started": False, "ready_tasks": [], "waiting_tasks": [], "landed": set(), **extra}


def test_a_dropped_need_is_reported_once_naming_the_dropped_task():
    assert plan_dropped_needs({"initiatives": [_initiative(dropped_needs=["t0"])]}) == [{
        "kind": "needs_chair", "initiative": "a", "cause": "need_dropped", "need": "t0",
        "reason": "a needed t0, which is dropped; the need no longer blocks it",
    }]


def test_a_dropped_need_already_reported_is_not_reported_again():
    facts = {"initiatives": [_initiative(dropped_needs=["t0", "t1"])], "dropped_need_reported": ["a|t0"]}
    assert [a["need"] for a in plan_dropped_needs(facts)] == ["t1"]


def test_an_initiative_without_dropped_needs_is_not_reported():
    assert plan_dropped_needs({"initiatives": [_initiative()]}) == []


def test_the_store_docket_names_the_dropped_needs_of_its_unbegun_tasks_only():
    rows = [
        _row("t", "ready", ("d", "o")), _row("u", "approved", ("e",)), _row("o", "ready"),
        _row("d", "dropped", initiative="b"), _row("e", "dropped", initiative="b"),
    ]
    [row] = [i for i in docket_from_rows(rows, NOW) if i["id"] == "a"]
    assert row["dropped_needs"] == ["d"]


def test_the_file_docket_and_the_facts_carry_the_dropped_needs_and_a_clean_initiative_carries_none():
    items = [_item("t", "ready", ("d",)), _item("d", "dropped", initiative="b"), _item("c", "ready", initiative="c")]
    facts = {f["id"]: f for f in initiative_facts(docket_by_land_at(items, 0, 4, {}), live=())}
    assert facts["a"]["dropped_needs"] == ["d"]
    assert "dropped_needs" not in facts["c"]


def _planned(items: list[dict]) -> list[dict]:
    initiatives = [{**f, "repo": "r1"} for f in initiative_facts(docket_by_land_at(items, 0, 4, {}), live=())]
    return plan_tick(_facts(initiatives=initiatives), datetime(2026, 12, 15, 12, 0, tzinfo=UTC))


def _launched(actions: list[dict]) -> list[str]:
    return [a["initiative"] for a in actions if a["kind"] in {"launch_epic", "relaunch"}]


def test_a_ready_task_whose_only_need_is_dropped_is_planned_for_launch():
    actions = _planned([_item("t", "ready", ("d",)), _item("d", "dropped", initiative="b")])
    assert _launched(actions) == ["a"]
    assert [a["need"] for a in actions if a.get("cause") == "need_dropped"] == ["d"]


def test_a_ready_task_with_a_dropped_need_and_an_open_need_is_not_launched():
    items = [_item("t", "ready", ("d", "o")), _item("o", "ready", initiative="b"), _item("d", "dropped", initiative="b")]
    assert "a" not in _launched(_planned(items))


def test_the_schedule_reads_a_phase_whose_only_need_is_dropped_as_ready_once_the_need_is_dropped():
    rows = [_item("t", "ready", ("d",)), _item("d", "dropped", initiative="b")]
    dispatch = {"max_in_flight": 5, "live_runs": 0, "hosts": []}

    def placed(items: list[dict]) -> list[str]:
        inputs = schedule_inputs_from_rows(
            items, [], [], dispatch, local="host-a", repos={}, land_at={}, live_phases=()  # type: ignore[arg-type]
        )
        return [p["status"] for i in inputs["initiatives"] for p in i["phases"]]

    assert placed(without_dropped_needs(rows)) == ["ready"]
    assert placed(rows) == ["blocked"]  # why the schedule must be given the rows without the dropped need


def test_the_reported_keys_come_from_the_need_dropped_rows_only():
    rows = [
        {"kind": "needs_chair", "action_json": '{"kind": "needs_chair", "initiative": "a", "cause": "need_dropped", "need": "t0"}'},
        {"kind": "needs_chair", "action_json": '{"kind": "needs_chair", "initiative": "a", "cause": "held_file", "path": "p"}'},
    ]
    assert dropped_need_keys(rows) == ["a|t0"]
