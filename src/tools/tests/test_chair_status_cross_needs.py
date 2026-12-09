from datetime import UTC, datetime

from agent_tools.chair_status import held_by_cross_needs, status_lines, waiting_lines

NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
OLD = "2026-12-09T07:00:00Z"
FRESH = "2026-12-09T11:59:00Z"


def _row(initiative: str, task: str, state: str, needs: list[str], at: str = OLD) -> dict[str, object]:
    return {"initiative": initiative, "task_id": task, "state": state, "needs_json": needs, "updated_at": at}


def test_a_ready_task_behind_another_initiatives_unmet_tasks_is_held_with_their_ids() -> None:
    rows = [
        _row("b", "b-1", "ready", ["b-0", "a-2", "a-1"]),
        _row("b", "b-0", "done", []),
        _row("a", "a-1", "ready", []),
        _row("a", "a-2", "in_progress", []),
    ]
    assert held_by_cross_needs(rows, NOW) == [("b-1", ("a-2", "a-1"))]


def test_a_task_held_for_less_than_a_pass_is_not_shown() -> None:
    rows = [_row("b", "b-1", "ready", ["a-1"], FRESH), _row("a", "a-1", "ready", [])]
    assert held_by_cross_needs(rows, NOW) == []


def test_a_done_or_own_initiative_need_does_not_hold() -> None:
    rows = [_row("b", "b-1", "ready", ["a-1", "b-0"]), _row("b", "b-0", "ready", []), _row("a", "a-1", "done", [])]
    assert held_by_cross_needs(rows, NOW) == []


def test_needs_may_arrive_as_json_text() -> None:
    rows = [{**_row("b", "b-1", "ready", []), "needs_json": '["a-1"]'}]
    assert held_by_cross_needs(rows, NOW) == [("b-1", ("a-1",))]


def test_the_waiting_section_names_each_task_and_its_blockers() -> None:
    assert waiting_lines([("b-1", ("a-1", "a-2"))]) == ["waiting:", "  b-1 waits on a-1, a-2"]
    assert waiting_lines([]) == []
    assert waiting_lines([], "OperationalError: no store") == ["waiting: cannot read the store: OperationalError: no store"]


def test_the_status_shows_the_waiting_section_before_the_queues_line() -> None:
    lines = status_lines(frozenset(), None, [], NOW, None, [], "", "", [("b-1", ("a-1",))])
    assert lines[-3:-1] == ["waiting:", "  b-1 waits on a-1"]
