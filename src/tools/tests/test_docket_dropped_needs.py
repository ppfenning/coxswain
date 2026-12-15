from agent_tools.chair_facts_derive import docket_by_land_at
from agent_tools.chair_plan_recover import initiative_first_unmet_need
from agent_tools.chair_read_docket import docket_from_rows

NOW = "2026-12-15T00:00:00Z"


def _row(task_id: str, state: str, needs: tuple[str, ...] = (), initiative: str = "a") -> dict:
    return {
        "kind": "task", "initiative": initiative, "task_id": task_id, "phase": "p1", "state": state,
        "needs": list(needs), "title": task_id, "surfaces": [], "body": "", "extra": {},
        "holder": None, "epoch": 0, "expires_at": "",
    }


def _only(docket: list[dict], initiative: str = "a") -> dict:
    return next(i for i in docket if i["id"] == initiative)


def test_a_ready_task_whose_only_need_is_a_dropped_task_is_ready_and_the_planner_finds_no_unmet_need():
    rows = [_row("t", "ready", ("d", "e")), _row("d", "dropped", initiative="b"), _row("e", "dropped")]
    row = _only(docket_from_rows(rows, NOW))
    assert [(t["id"], t["needs"]) for t in row["ready_tasks"]] == [("t", [])]
    assert row["waiting_tasks"] == []
    assert initiative_first_unmet_need(row) is None


def test_a_dropped_need_beside_an_open_need_leaves_the_task_waiting_on_the_open_one():
    rows = [_row("t", "ready", ("d", "o")), _row("o", "ready", initiative="b"), _row("d", "dropped", initiative="b")]
    row = _only(docket_from_rows(rows, NOW))
    assert row["ready_tasks"] == []
    assert [(t["id"], t["needs"]) for t in row["waiting_tasks"]] == [("t", ["o"])]
    assert initiative_first_unmet_need(row) == "o"


def test_rows_with_no_dropped_task_keep_their_needs():
    rows = [_row("o", "ready"), _row("t", "ready", ("o",))]
    row = _only(docket_from_rows(rows, NOW))
    assert [t["id"] for t in row["ready_tasks"]] == ["o"]
    assert [(t["id"], t["needs"]) for t in row["waiting_tasks"]] == [("t", ["o"])]
    assert initiative_first_unmet_need(row) is None


def _item(task_id: str, state: str, needs: tuple[str, ...] = (), initiative: str = "a") -> dict:
    return {"id": task_id, "initiative": initiative, "phase": "p1", "state": state, "needs": list(needs), "surfaces": []}


def test_the_file_docket_drops_a_dropped_need_too():
    items = [_item("t", "ready", ("d",)), _item("d", "dropped", initiative="b")]
    row = _only(docket_by_land_at(items, 0, 4, {})["initiatives"])
    assert [(t["id"], t["needs"]) for t in row["ready_tasks"]] == [("t", [])]
    assert initiative_first_unmet_need(row) is None
