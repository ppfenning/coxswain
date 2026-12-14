"""An intake with an unusable repo is reported once and skipped; the next ready intake takes its slot."""

from datetime import UTC, datetime
from pathlib import Path

from test_chair_decompose_gate import _facts

from agent_tools.chair_facts_derive import decompose_bad_repo_edge
from agent_tools.chair_plan import plan_tick

PATH = "intake/2026-12-01-bad.md"
NEXT = "intake/2026-12-02-next.md"
AT = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
REASON = "repo /wt/root/p1 is inside the worktrees root /wt/root, not a checkout a decompose can sync"


def _plan(cap: int, **overrides: object) -> list:
    facts = _facts(
        intake=[PATH, NEXT],
        dispatch={"max_in_flight": cap, "live_runs": 0, "hosts": []},
        limits={"hard_stop": False, "weekly_fraction": 0.1, "hard_stop_fraction": 0.9, "launch_cap": cap},
        **overrides,
    )
    return plan_tick(facts, AT)


def _launched(actions: list) -> list[str]:
    return [path for a in actions if a["kind"] == "launch_decompose" for path in a["intake_ids"]]


def _needs_chair(actions: list) -> list:
    return [a for a in actions if a["kind"] == "needs_chair"]


def test_without_a_bad_repo_the_first_intake_takes_the_one_slot() -> None:
    assert _launched(_plan(1)) == [PATH]


def test_a_bad_first_intake_gives_up_the_one_slot_to_the_next() -> None:
    actions = _plan(1, decompose_bad_repo={PATH: REASON})
    assert _launched(actions) == [NEXT]
    [raised] = _needs_chair(actions)
    assert (raised["intake"], raised["cause"]) == (PATH, "decompose_bad_repo")
    assert PATH in raised["reason"] and "/wt/root/p1" in raised["reason"]


def test_with_room_for_both_only_the_good_intake_launches() -> None:
    actions = _plan(5, decompose_bad_repo={PATH: REASON})
    assert _launched(actions) == [NEXT]
    assert len(_needs_chair(actions)) == 1


def test_once_reported_the_bad_intake_plans_nothing_and_records_nothing() -> None:
    actions = _plan(1, decompose_bad_repo={PATH: REASON}, decompose_bad_repo_reported=[PATH])
    assert _needs_chair(actions) == []
    assert _launched(actions) == [NEXT]


def test_a_launch_that_failed_at_sync_on_a_missing_repo_hands_the_slot_on(tmp_path: Path) -> None:
    # The failed sync is the launch_decompose row below; the fact the planner reads is decompose_bad_repo, derived
    # by the edge from the intake row's recorded repo, which is not a directory.
    rows = [{"task_id": Path(PATH).stem, "extra": {"repo": str(tmp_path / "gone")}}, {"task_id": Path(NEXT).stem, "extra": {"repo": str(tmp_path)}}]
    failed = {"kind": "launch_decompose", "intake_ids": [PATH], "status": "failed", "reason": "sync failed"}
    bad, reported = decompose_bad_repo_edge(rows, [PATH, NEXT], [failed], str(tmp_path))  # type: ignore[arg-type]
    assert list(bad) == [PATH] and reported == []
    actions = _plan(1, decompose_bad_repo=bad, decompose_bad_repo_reported=reported)
    assert _launched(actions) == [NEXT]
    [raised] = _needs_chair(actions)
    assert raised["intake"] == PATH and str(tmp_path / "gone") in raised["reason"]
    again = _plan(1, decompose_bad_repo=bad, decompose_bad_repo_reported=[PATH])
    assert _needs_chair(again) == [] and _launched(again) == [NEXT]
