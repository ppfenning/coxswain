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


def test_a_ready_task_whose_only_need_is_a_dropped_task_of_another_initiative_is_ready():
    row = _only(docket_from_rows([_row("t", "ready", ("d",)), _row("d", "dropped", initiative="b")], NOW))
    assert [t["id"] for t in row["ready_tasks"]] == ["t"]
    assert row["ready_tasks"][0]["needs"] == []
    assert row["waiting_tasks"] == []
    assert row["dropped_needs"] == ["d"]


def test_a_dropped_need_beside_an_open_need_leaves_the_task_waiting_on_the_open_one():
    rows = [_row("t", "ready", ("d", "o")), _row("o", "ready", initiative="b"), _row("d", "dropped", initiative="b")]
    row = _only(docket_from_rows(rows, NOW))
    assert row["ready_tasks"] == []
    waiting = next(t for t in row["waiting_tasks"] if t["id"] == "t")
    assert waiting["needs"] == ["o"]
    assert next(n for n in waiting["needs"] if n not in row["landed"]) == "o"
    assert row["dropped_needs"] == ["d"]


def test_a_dropped_need_in_the_same_initiative_is_named_too():
    row = _only(docket_from_rows([_row("t", "ready", ("d",)), _row("d", "dropped")], NOW))
    assert [t["id"] for t in row["ready_tasks"]] == ["t"]
    assert row["waiting_tasks"] == []
    assert row["dropped_needs"] == ["d"]


def test_dropped_needs_are_sorted_and_name_only_those_a_ready_task_needs():
    rows = [
        _row("t", "ready", ("z", "m")), _row("z", "dropped", initiative="b"), _row("m", "dropped", initiative="b"),
        _row("x", "dropped", initiative="b"),
    ]
    assert _only(docket_from_rows(rows, NOW))["dropped_needs"] == ["m", "z"]


def test_rows_with_no_dropped_task_carry_no_dropped_needs_and_keep_their_needs():
    rows = [_row("o", "ready"), _row("t", "ready", ("o",))]
    row = _only(docket_from_rows(rows, NOW))
    assert "dropped_needs" not in row
    assert [t["id"] for t in row["ready_tasks"]] == ["o"]
    assert [(t["id"], t["needs"]) for t in row["waiting_tasks"]] == [("t", ["o"])]
    assert row["held_tasks"] == []
