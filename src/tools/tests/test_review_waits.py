from agent_tools.chair_initiative_review import review_changes
from harness import phase_pick

REVIEW = {"phase": "initiative", "state": "ready", "initiative": "init"}


def _sibling(state: str, initiative: str = "init") -> dict:
    return {"phase": "fix-1", "state": state, "initiative": initiative}


def test_review_beside_an_open_sibling_is_held() -> None:
    assert phase_pick.review_held(REVIEW, [REVIEW, _sibling("claimed")])


def test_review_beside_a_finished_sibling_is_not_held() -> None:
    assert not phase_pick.review_held(REVIEW, [REVIEW, _sibling("finished")])


def test_review_beside_an_open_sibling_of_another_initiative_is_not_held() -> None:
    assert not phase_pick.review_held(REVIEW, [_sibling("ready", "other")])


def _changes(sibling_state: str | None, fix_task: str = "approved") -> list[dict]:
    """A waiting review of a whole initiative. `sibling_state` is the `fix-1` queue row's state, None for no row;
    `fix_task` is the state of the `fix-1` task row."""
    merged = ("p1", "fix-1") if fix_task == "approved" else ("p1",)
    record = {"initiative": "init", "lane_model": "phase", "state": "building",
              "phases": {p: {"state": "merged", "tip": "t"} for p in merged}}
    tasks = [{"initiative": "init", "task_id": "t1", "phase": "p1", "state": "approved"},
             {"initiative": "init", "task_id": "t2", "phase": "fix-1", "state": fix_task}]
    stored = [{"initiative": "init", "phase": "initiative", "kind": "initiative_review", "state": "waiting"}]
    if sibling_state:
        stored.append({"initiative": "init", "phase": "fix-1", "kind": "build", "state": sibling_state, "seq": 1})
    return review_changes([record], tasks, stored, {}, lambda repo: [])


def _releases(changes: list[dict]) -> list[tuple]:
    return [(c["op"], c["initiative"], c["phase"]) for c in changes if c["op"] == "release"]


def test_review_changes_does_not_release_a_waiting_review_while_a_sibling_is_claimed() -> None:
    assert _releases(_changes("claimed")) == []


def test_review_changes_releases_a_waiting_review_once_its_sibling_is_finished() -> None:
    assert _releases(_changes("finished")) == [("release", "init", "initiative")]


def test_review_changes_does_not_release_a_waiting_review_while_the_fix_task_is_ready_with_no_queue_row() -> None:
    assert _releases(_changes(None, fix_task="ready")) == []


def test_review_beside_a_ready_task_with_no_queue_row_is_held() -> None:
    assert phase_pick.review_held(REVIEW, [REVIEW], [{"phase": "fix-1", "state": "ready"}])


def test_review_beside_a_ready_task_whose_queue_row_is_finished_is_not_held() -> None:
    assert not phase_pick.review_held(REVIEW, [REVIEW, _sibling("finished")], [{"phase": "fix-1", "state": "ready"}])


def test_review_beside_an_approved_task_with_no_queue_row_is_not_held() -> None:
    assert not phase_pick.review_held(REVIEW, [REVIEW], [{"phase": "fix-1", "state": "approved"}])


def test_review_beside_a_ready_task_of_another_initiative_is_not_held() -> None:
    assert not phase_pick.review_held(REVIEW, [REVIEW], [{"initiative": "other", "phase": "fix-1", "state": "ready"}])
