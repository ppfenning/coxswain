import pytest

from agent_tools.chair_initiative_review import review_changes
from agent_tools.route_status import initiative_summaries
from harness import phase_pick

REVIEW = {"phase": "initiative", "state": "ready", "initiative": "init"}


def _sibling(state: str, merged: bool = False) -> dict:
    return {"phase": "fix-1", "state": state, "initiative": "init", "merged": merged}


@pytest.mark.parametrize("state", ["ready", "claimed", "in_progress", "built", "approved"])
def test_review_beside_an_open_sibling_is_held(state: str) -> None:
    assert phase_pick.review_held(REVIEW, [REVIEW, _sibling(state)])


@pytest.mark.parametrize("state", ["finished", "cancelled", "quarantined", "waiting", "blocked"])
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


def test_the_dashboard_counts_the_ready_fix_task_of_an_initiative_with_a_review_item() -> None:
    def item(id: str, phase: str) -> dict:
        return {"id": id, "file": f"{id}.md", "initiative": "init", "phase": phase, "state": "ready", "needs": [], "merged": False}

    items = [item("init-review", "initiative"), item("init-fix-1", "fix-1")]
    assert initiative_summaries(items) == [{"id": "init", "phase": "fix-1", "ready": 1}]


def _review_stored(sibling_state: str) -> list[dict]:
    review = {"initiative": "init", "phase": "initiative", "kind": "initiative_review", "state": "waiting"}
    return [review, {"initiative": "init", "phase": "fix-1", "kind": "build", "state": sibling_state, "seq": 1}]


def _changes(sibling_state: str) -> list[dict]:
    return review_changes([{"initiative": "init", "lane_model": "phase"}], [], _review_stored(sibling_state), {}, lambda repo: [])


def test_review_changes_does_not_release_a_waiting_review_while_a_sibling_is_claimed() -> None:
    assert [c for c in _changes("claimed") if c["op"] == "release"] == []


def test_review_changes_releases_a_waiting_review_once_its_sibling_is_finished() -> None:
    assert [(c["op"], c["initiative"], c["phase"]) for c in _changes("finished")] == [("release", "init", "initiative")]
