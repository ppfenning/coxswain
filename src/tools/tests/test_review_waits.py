import pytest

from agent_tools.route_status import initiative_summaries
from harness import phase_pick

REVIEW = {"phase": "initiative", "state": "ready", "initiative": "init"}


def _sibling(state: str, merged: bool = False) -> dict:
    return {"phase": "fix-1", "state": state, "initiative": "init", "merged": merged}


@pytest.mark.parametrize("state", ["ready", "claimed", "in_progress", "built", "approved"])
def test_review_beside_an_open_sibling_is_held(state: str) -> None:
    assert phase_pick.review_held(REVIEW, [REVIEW, _sibling(state)])


@pytest.mark.parametrize("state", ["finished", "cancelled", "quarantined", "waiting", "blocked", "done", "dropped", "todo"])
def test_review_beside_a_sibling_that_is_not_open_is_not_held(state: str) -> None:
    assert not phase_pick.review_held(REVIEW, [REVIEW, _sibling(state)])


def test_review_beside_an_approved_merged_sibling_is_not_held() -> None:
    assert not phase_pick.review_held(REVIEW, [_sibling("approved", merged=True)])


def test_a_lone_review_row_does_not_hold_itself() -> None:
    assert not phase_pick.review_held(REVIEW, [REVIEW])


def test_an_ordinary_row_is_never_held() -> None:
    assert not phase_pick.review_held(_sibling("ready"), [_sibling("claimed")])


def test_choices_drops_a_held_review_row_and_keeps_it_once_the_fix_is_finished() -> None:
    now = "2026-12-05T00:00:00Z"
    review = {**REVIEW, "ready_at": now, "attempts": 0}
    assert phase_pick.choices([review], [], 1, now, [_sibling("claimed")]) == []
    assert phase_pick.choices([review], [], 1, now, [_sibling("finished")]) == [review]


def test_the_dashboard_counts_the_fix_phase_ready_and_not_the_held_review() -> None:
    def item(id: str, phase: str) -> dict:
        return {"id": id, "file": f"{id}.md", "initiative": "init", "phase": phase, "state": "ready", "needs": [], "merged": False}

    assert initiative_summaries([item("initiative", "p2"), item("fix", "p1")]) == [{"id": "init", "phase": "p1", "ready": 1}]
