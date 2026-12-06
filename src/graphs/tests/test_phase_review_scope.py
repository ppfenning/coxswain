"""The phase review is handed its own tasks as the goal and later phases as planned elsewhere."""

from harness.epic_context import phase_scope

BODY = "Change 1 adds the reader. Change 2 adds the writer."
INITIATIVE = {"id": "init", "body": BODY, "phases": [{"id": "p1"}, {"id": "p2"}]}
ITEMS = [
    {"id": "t1", "phase": "p1", "title": "Add the reader", "body": "The reader returns rows."},
    {"id": "t2", "phase": "p2", "title": "Add the writer", "body": "The writer stores rows."},
]


def test_the_first_phase_goal_lists_only_its_own_task() -> None:
    phase, _ = phase_scope(INITIATIVE, ITEMS, "p1")
    goal = str(phase["goal"])
    assert "t1" in goal and "Add the reader" in goal and "The reader returns rows." in goal
    assert "Add the writer" not in goal
    assert BODY not in goal


def test_the_initiative_body_is_the_context() -> None:
    phase, _ = phase_scope(INITIATIVE, ITEMS, "p1")
    assert phase["id"] == "p1"
    assert phase["initiative_goal"] == BODY


def test_later_phase_tasks_are_planned_elsewhere() -> None:
    _, planned = phase_scope(INITIATIVE, ITEMS, "p1")
    assert planned == [{"id": "t2", "phase": "p2", "title": "Add the writer", "done_when": "The writer stores rows."}]


def test_the_last_phase_has_nothing_planned_elsewhere() -> None:
    _, planned = phase_scope(INITIATIVE, ITEMS, "p2")
    assert planned == []


def test_a_recorded_goal_leads_the_task_lines() -> None:
    initiative = {**INITIATIVE, "phases": [{"id": "p1", "goal": "Readers work."}, {"id": "p2"}]}
    phase, _ = phase_scope(initiative, ITEMS, "p1")
    goal = str(phase["goal"])
    assert goal.startswith("Readers work.")
    assert goal.index("Readers work.") < goal.index("Add the reader")
    assert "Readers work." not in str(phase["initiative_goal"])
