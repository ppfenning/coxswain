import pytest

from agent_tools import route_status
from agent_tools.route_status import REVIEW_TASK_ID, initiative_summaries, review_holds


def _item(id: str, phase: str, state: str, merged: bool = False) -> dict:
    return {"id": id, "file": f"{id}.md", "initiative": "init", "phase": phase, "state": state, "needs": [], "merged": merged}


def _review(phase: str = "p2", state: str = "ready") -> dict:
    return _item(REVIEW_TASK_ID, phase, state)


def test_the_review_id_is_the_initiative_row() -> None:
    assert route_status.REVIEW_TASK_ID == "initiative"


def test_review_beside_a_ready_fix_is_held_and_the_fix_phase_is_reported() -> None:
    review, fix = _review(), _item("fix", "p1", "ready")
    assert review_holds(review, [review, fix]) == [fix]
    assert initiative_summaries([review, fix]) == [{"id": "init", "phase": "p1", "ready": 1}]


def test_review_in_the_same_phase_is_left_out_of_the_ready_count() -> None:
    review, fix, other = _review("p1"), _item("fix", "p1", "ready"), _item("other", "p1", "ready")
    assert review_holds(review, [review, fix, other]) == [fix, other]
    assert initiative_summaries([review, fix, other]) == [{"id": "init", "phase": "p1", "ready": 2}]


def test_review_beside_an_in_progress_sibling_is_held() -> None:
    review, fix = _review(), _item("fix", "p1", "in_progress")
    assert review_holds(review, [review, fix]) == [fix]
    assert initiative_summaries([review, fix]) == []


def test_review_beside_an_approved_unmerged_sibling_is_held() -> None:
    review, fix = _review(), _item("fix", "p1", "approved")
    assert review_holds(review, [review, fix]) == [fix]
    assert initiative_summaries([review, fix]) == [{"id": "init", "phase": None, "ready": 0, "awaiting_merge": 1}]


@pytest.mark.parametrize(
    "sibling",
    [
        _item("fix", "p2", "approved", True),
        _item("fix", "p2", "done"),
        _item("fix", "p2", "quarantined"),
        _item("fix", "p2", "blocked"),
        _item("fix", "p2", "dropped"),
        _item("fix", "p2", "todo"),
    ],
    ids=["merged", "done", "quarantined", "blocked", "dropped", "todo"],
)
def test_a_sibling_that_is_not_open_holds_nothing(sibling: dict) -> None:
    review = _review("p1")
    assert review_holds(review, [review, sibling]) == []
    assert initiative_summaries([review, sibling]) == [{"id": "init", "phase": "p1", "ready": 1}]


def test_an_ordinary_ready_task_is_never_held() -> None:
    fix, other = _item("fix", "p1", "ready"), _item("other", "p1", "in_progress")
    assert review_holds(fix, [fix, other]) == []
    assert initiative_summaries([fix, other]) == [{"id": "init", "phase": "p1", "ready": 1}]


def test_a_lone_review_row_does_not_hold_itself() -> None:
    review = _review("p1")
    assert review_holds(review, [review]) == []
    assert initiative_summaries([review]) == [{"id": "init", "phase": "p1", "ready": 1}]
