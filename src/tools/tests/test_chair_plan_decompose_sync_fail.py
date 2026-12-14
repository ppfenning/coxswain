"""An intake whose launch failed at sync backs off, then escalates; the next ready intake takes the one slot."""

from datetime import UTC, datetime, timedelta

from test_chair_decompose_gate import _facts

from agent_tools.chair_exec_land import sync_failure_line
from agent_tools.chair_facts import decompose_miss_facts
from agent_tools.chair_plan import plan_tick

BAD = "intake/2026-12-01-bad.md"
NEXT = "intake/2026-12-02-next.md"
FIRST = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
OUTPUT = "routing: launch on host-a failed at sync: updating /wt/root/p1/_repo on host-a exited 1: cannot enter"


def _failed(minutes: int) -> dict:
    when = (FIRST + timedelta(minutes=minutes)).isoformat()
    return {
        "kind": "launch_decompose", "status": "failed", "intake_ids": [BAD], "ts": when,
        "sync_failed": sync_failure_line(OUTPUT), "fingerprint": "fp1",
    }


def _plan(failures: int) -> list:
    misses = decompose_miss_facts([_failed(i) for i in range(failures)])  # type: ignore[arg-type]
    facts = _facts(
        intake=[BAD, NEXT],
        dispatch={"max_in_flight": 1, "live_runs": 0, "hosts": []},
        limits={"hard_stop": False, "weekly_fraction": 0.1, "hard_stop_fraction": 0.9, "launch_cap": 1},
        decompose_misses=misses,
        decompose_miss_fingerprints={BAD: "fp1"},
    )
    return plan_tick(facts, FIRST + timedelta(minutes=failures))


def _launched(actions: list) -> list[str]:
    return [path for a in actions if a["kind"] == "launch_decompose" for path in a["intake_ids"]]


def test_the_sync_failure_line_is_the_one_naming_the_failed_sync() -> None:
    assert sync_failure_line(f"queued\n{OUTPUT}\n") == OUTPUT
    assert sync_failure_line("routing: no idea file at x.md") is None


def test_an_intake_that_failed_at_sync_yields_the_slot_to_the_next_intake() -> None:
    actions = _plan(1)
    assert _launched(actions) == [NEXT]
    assert [a for a in actions if a["kind"] == "needs_chair"] == []


def test_three_sync_failures_escalate_once_naming_the_intake_and_the_sync_line() -> None:
    actions = _plan(3)
    assert _launched(actions) == [NEXT]
    [raised] = [a for a in actions if a["kind"] == "needs_chair"]
    assert raised["intake"] == BAD and "failed at sync" in raised["reason"]
