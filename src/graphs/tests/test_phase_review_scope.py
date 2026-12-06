"""The phase review is handed its own tasks as the goal and later phases as planned elsewhere."""

from graphs.delivery import phase_validate
from graphs.delivery.phase_review import _ticket
from harness.epic_context import done_when, phase_scope
from harness.phase_lane import LaneClaim, review_args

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


def test_done_when_is_one_line_of_the_body() -> None:
    assert (
        done_when("Intro paragraph.\n\nDone when: the reader returns rows.\nMore prose.") == "the reader returns rows."
    )
    assert done_when("First line.\nSecond line.") == "First line."
    assert done_when("") == ""


def test_a_phase_without_a_recorded_goal_names_itself_not_the_initiative_body() -> None:
    phase, _ = phase_scope(INITIATIVE, ITEMS, "p1")
    assert str(phase["goal"]).startswith("phase 'p1' of initiative 'init'")


def test_the_lane_review_prompt_carries_the_scope_and_the_later_task() -> None:
    phase, planned = phase_scope(INITIATIVE, ITEMS, "p1")
    claim = LaneClaim("init", "p1", "worker-a", 1)
    context = {"initiative_goal": phase["initiative_goal"], "planned_elsewhere": planned}
    args = review_args(
        "run-1", "2026-12-05", {}, claim, 1, str(phase["goal"]), ["t1: Add the reader"], "", {}, [], context
    )
    prompt = _ticket(args)
    goal_block, _, rest = prompt.partition("THE INITIATIVE'S GOAL, context only and not a checklist:")
    assert "t1: Add the reader. Done when: The reader returns rows." in goal_block
    assert "t2" not in goal_block and BODY not in goal_block
    assert BODY in rest
    assert "PLANNED ELSEWHERE, later phases' work and not this phase's:" in prompt
    assert "- t2 (p2): Add the writer. Done when: The writer stores rows." in prompt
    assert "a missing item owned by one of them is not a finding and not grounds for reject" in prompt


def test_the_validator_prompt_carries_the_scope_and_the_later_task() -> None:
    phase, planned = phase_scope(INITIATIVE, ITEMS, "p1")
    seen: list[str] = []

    class Runner:
        def run(self, **kw: object) -> dict[str, object]:
            seen.append(str(kw["prompt"]))
            return {
                "satisfied": True,
                "gaps": [],
                "reasoning": "ok",
                "goal_met": True,
                "partial": False,
                "missing": [],
                "quarantine_blocks_dependents": False,
            }

    state = {
        "phase": phase,
        "tasks": [
            {
                "id": "t1",
                "title": "Add the reader",
                "description": "d",
                "evidence": [],
                "change_facts": {},
                "review_verdict": "approve",
                "patch": "",
                "worktree": "",
            }
        ],
        "planned_elsewhere": planned,
        "quarantined": [],
    }
    phase_validate.run(
        {
            "run_id": "r",
            "date": "2026-12-05",
            "cartridge": {"cartridge_sha": "sha", "skills": {"validate_phase": "acme-skills:validate-phase"}},
            "phase_state": state,
        },
        Runner(),
    )
    final = seen[-1]
    assert BODY in final and "- t2 (p2): Add the writer. Done when: The writer stores rows." in final
    assert "not a gap of this phase" in final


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


def test_planned_elsewhere_lines_is_one_line_per_task() -> None:
    tasks = [
        {"id": "t2", "phase": "p2-refund", "title": "Title", "done_when": "Done"},
        {"id": "t3", "phase": "p3", "title": "Other", "done_when": "Finished"},
    ]
    assert phase_validate.planned_elsewhere_lines(tasks) == (
        "- t2 (p2-refund): Title. Done when: Done\n- t3 (p3): Other. Done when: Finished"
    )
    assert phase_validate.planned_elsewhere_lines([]) == ""
