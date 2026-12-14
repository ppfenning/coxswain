"""An intake with an unusable repo is reported once and skipped; the next ready intake takes its slot."""

from datetime import UTC, datetime

from test_chair_decompose_gate import _facts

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


def test_a_bad_first_intake_is_reported_once_and_gives_the_one_slot_to_the_next() -> None:
    actions = _plan(1, decompose_bad_repo={PATH: REASON})
    assert _launched(actions) == [NEXT]
    [raised] = _needs_chair(actions)
    assert (raised["intake"], raised["cause"]) == (PATH, "decompose_bad_repo")
    assert PATH in raised["reason"] and "/wt/root/p1" in raised["reason"]
    again = _plan(1, decompose_bad_repo={PATH: REASON}, decompose_bad_repo_reported=[PATH])
    assert _needs_chair(again) == [] and _launched(again) == [NEXT]
