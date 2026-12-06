"""The phase review is scoped to the phase's own tasks; later phases' tasks reach it as planned elsewhere."""

from __future__ import annotations

from harness.epic_context import done_when_of, phase_goal, planned_elsewhere
from tests.test_epic_driver import cart, drive, initiative, repo  # noqa: F401

TWO_PHASES = {
    "id": "ship",
    "body": "measure the join, then cut traffic over",
    "phases": ["p1-measure", "p2-cutover"],
    "items": [
        {"id": "t1-probe", "phase": "p1-measure", "title": "probe", "body": "Read the schema.\n\nThe probe prints every column."},
        {"id": "t9-cut", "phase": "p2-cutover", "title": "cut over", "body": "Move traffic.\n\nTraffic reads the new table."},
    ],
}


def test_the_last_body_paragraph_is_the_done_when_line_and_a_field_wins() -> None:
    assert done_when_of(TWO_PHASES["items"][0]) == "The probe prints every column."
    assert done_when_of({"body": "only", "done_when": "it ships"}) == "it ships"
    assert done_when_of({}) == ""


def test_the_phase_goal_is_its_own_tasks_and_never_a_later_phases_done_when() -> None:
    goal = phase_goal(TWO_PHASES, "p1-measure")
    assert "t1-probe: probe. Done when: The probe prints every column." in goal
    assert "Traffic reads the new table" not in goal and "cut traffic over" not in goal


def test_a_recorded_phase_goal_still_wins() -> None:
    recorded = {**TWO_PHASES, "phases": [{"id": "p1-measure", "goal": "the join is timed"}, {"id": "p2-cutover"}]}
    assert phase_goal(recorded, "p1-measure") == "the join is timed"


def test_planned_elsewhere_is_the_later_phases_tasks_only() -> None:
    assert planned_elsewhere(TWO_PHASES, "p1-measure") == [
        {"id": "t9-cut", "phase": "p2-cutover", "title": "cut over", "done_when": "Traffic reads the new table."}
    ]
    assert planned_elsewhere(TWO_PHASES, "p2-cutover") == []


def test_a_real_run_hands_the_validator_its_own_goal_and_the_later_task_as_planned_elsewhere(repo, cart, tmp_path) -> None:  # noqa: F811
    _, runner = drive(repo, cart, tmp_path)
    prompt = next(c["prompt"] for c in runner.calls if c["role"] == "validate_phase")
    elsewhere = prompt.index("PLANNED ELSEWHERE")
    assert "Phase: p1-foundations" in prompt
    assert "t3-cutover" not in prompt[:elsewhere] and "t3-cutover" in prompt[elsewhere:]
    assert "Done when: move traffic" in prompt[elsewhere:]
    assert "Done when: time the join" in prompt[:elsewhere]
    assert "make the vendor join measurable end to end" in prompt[:elsewhere].split("THE INITIATIVE'S GOAL")[1]
