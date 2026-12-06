"""The phase review is scoped to the phase's own tasks; later phases' tasks reach it as planned elsewhere."""

from __future__ import annotations

from graphs.delivery.phase_review import _ticket
from harness import initiative_review, phase_lane
from harness.epic_context import done_when_of, initiative_context, phase_goal, planned_elsewhere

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


def test_an_evidence_section_is_never_read_as_the_done_when_line() -> None:
    body = "Read the schema.\n\nThe probe prints every column.\n\n## Evidence 2026-12-04\n\nRound 9 rejected it."
    assert done_when_of({"body": body}) == "The probe prints every column."


def test_a_later_task_s_done_when_line_is_clipped_but_the_task_stays_listed() -> None:
    long_task = {"id": "t9-cut", "phase": "p2-cutover", "title": "cut over", "body": "Move.\n\n" + "x" * 1000}
    listed = planned_elsewhere({**TWO_PHASES, "items": [TWO_PHASES["items"][0], long_task]}, "p1-measure")
    assert [p["id"] for p in listed] == ["t9-cut"]
    assert len(listed[0]["done_when"]) == 241 and listed[0]["done_when"].endswith("…")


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


def test_the_phase_review_reads_its_own_goal_and_the_later_task_as_planned_elsewhere() -> None:
    claim = phase_lane.LaneClaim("ship", "p1-measure", "w1", 1)
    args = phase_lane.review_args("ship.p1-2", "2026-12-06", {}, claim, 1, phase_goal(TWO_PHASES, "p1-measure"),
                                  ["t1-probe: probe"], "diff", {}, (), initiative_context(TWO_PHASES),
                                  planned_elsewhere(TWO_PHASES, "p1-measure"))
    ticket = _ticket(args)
    elsewhere = ticket.index("PLANNED ELSEWHERE")
    assert "t9-cut" not in ticket[:elsewhere] and "t9-cut (phase p2-cutover): cut over" in ticket[elsewhere:]
    assert "Done when: Traffic reads the new table." in ticket[elsewhere:]
    assert "Done when: The probe prints every column." in ticket[: ticket.index("THE INITIATIVE'S GOAL")]
    assert "is not a finding" in ticket[elsewhere:]


def test_the_initiative_review_gets_neither_the_initiative_goal_nor_a_planned_elsewhere_list() -> None:
    claim = phase_lane.LaneClaim("ship", initiative_review.QUEUE_PHASE, "w1", 1)
    args = phase_lane.review_args("ship.r-2", "2026-12-06", {}, claim, 1, "the whole goal", [], "diff", {}, (),
                                  "prose", planned_elsewhere(TWO_PHASES, "p1-measure"))
    assert "initiative_goal" not in args and "planned_elsewhere" not in args
    assert "PLANNED ELSEWHERE" not in _ticket(args) and "context only" not in _ticket(args)
