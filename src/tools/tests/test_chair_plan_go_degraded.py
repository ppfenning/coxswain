from datetime import UTC, datetime

import pytest

from agent_tools import pacing
from agent_tools.chair_exec_land import argv_for
from agent_tools.chair_facts import limits_facts
from agent_tools.chair_plan import plan_tick
from agent_tools.chair_types import Facts

_NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
_POLICY = pacing.Policy(
    pace_thresholds=(1.2, 1.5, 2.0),
    tier_ladder=("deep", "standard", "cheap"),
    effort_ladder=("high", "low"),
    min_headroom_usd=1.0,
)
_LANES = 2
_CEILING_KEYS = {"tier_ceiling", "effort_ceiling"}


def _limits(verdict: str, lanes: int = _LANES) -> dict:
    assessment = pacing.Assessment(0.2, 0.5, 20.0, 10.0, verdict, "standard", "low", None, "literal")
    return limits_facts(assessment, _POLICY, None, lanes)


def _initiative(id: str) -> dict:
    return {"id": id, "repo": f"repo-{id}", "started": False, "ready_tasks": [{"id": f"{id}-t", "needs": []}], "landed": set()}


def _facts(verdict: str) -> Facts:
    return {  # type: ignore[return-value]
        "lease": {"holder": "a", "host": "h", "epoch": 7, "mine": True, "released": False, "stale": False},
        "limits": _limits(verdict),
        "dispatch": {"max_in_flight": 5, "live_runs": 0, "hosts": []},
        "approved": [],
        "initiatives": [_initiative("a"), _initiative("b"), _initiative("c")],
        "quarantines": [],
        "intake": [],
        "work_store_ready": True,
        "sources_configured": True,
        "remote_unfetched": {},
        "run_exited": {},
        "schema_deaths": {},
        "lost_runs": {},
        "last_housekeeping_at": None,
        "housekeeping_hours": 24.0,
        "stale_days": 7,
        "stale_candidates": [],
        "stall_candidates": [],
        "home": {},
    }


def _launches(verdict: str) -> list[dict]:
    return [a for a in plan_tick(_facts(verdict), _NOW) if a["kind"] == "launch_epic"]


@pytest.mark.parametrize(("verdict", "launches"), [("go", _LANES), ("go_degraded", _LANES), ("hold", 0), ("stop", 0)])
def test_each_verdict_plans_launches_up_to_its_lane_cap(verdict, launches):
    assert len(_launches(verdict)) == launches


def test_go_degraded_launches_carry_the_verdicts_ceilings_and_go_launches_carry_none():
    assert {(a["tier_ceiling"], a["effort_ceiling"]) for a in _launches("go_degraded")} == {("standard", "low")}
    assert all(_CEILING_KEYS.isdisjoint(a) for a in _launches("go"))


_CEILINGS = {"tier_ceiling": "standard", "effort_ceiling": "low"}
_FLAGS = ["--tier-ceiling", "standard", "--effort-ceiling", "low"]


def test_an_epic_launch_on_a_lane_host_carries_the_ceilings_after_on():
    argv = argv_for({"kind": "launch_epic", "initiative": "x", "host": "host-a", **_CEILINGS})  # type: ignore[arg-type]
    assert argv[argv.index("--on") :] == ["--on", "host-a", *_FLAGS]


@pytest.mark.parametrize("kind", ["launch_epic", "relaunch", "retry"])
def test_a_launch_argv_ends_in_the_actions_ceilings(kind):
    assert argv_for({"kind": kind, "initiative": "x", **_CEILINGS})[-4:] == _FLAGS  # type: ignore[arg-type]


def test_a_rescue_argv_ends_in_the_actions_ceilings():
    action = {"kind": "rescue", "initiative": "x", "task_id": "t", **_CEILINGS}
    assert argv_for(action)[-4:] == _FLAGS  # type: ignore[arg-type]


def test_a_decompose_argv_ends_in_the_actions_ceilings():
    action = {"kind": "launch_decompose", "intake_ids": ["idea"], **_CEILINGS}
    assert argv_for(action, "init-x")[-4:] == _FLAGS  # type: ignore[arg-type]


@pytest.mark.parametrize("action", [{"kind": "launch_epic", "initiative": "x"}, {"kind": "rescue", "initiative": "x", "task_id": "t"}])
def test_a_launch_argv_without_ceilings_passes_neither_flag(action):
    argv = argv_for(action)  # type: ignore[arg-type]
    assert "--tier-ceiling" not in argv and "--effort-ceiling" not in argv


_LITERAL = {"hard_stop": False, "weekly_fraction": 0.5, "hard_stop_fraction": 0.9, "launch_cap": 2, "go_degraded": True}
_CHEAP_LOW = {"tier_ceiling": "cheap", "effort_ceiling": "low"}
_HOLD = {"land": {"repo": "repo-a", "pr": 1, "commit": "abc"}, "failing_command": ["pytest"], "tail": "boom", "cause": "smoke_failed"}


def _literal_launches(**limits) -> list[dict]:
    facts = {**_facts("go"), "limits": {**_LITERAL, **limits}}
    return [a for a in plan_tick(facts, _NOW) if a["kind"] == "launch_epic"]  # type: ignore[arg-type]


def test_literal_go_degraded_limits_plan_capped_launches_stamped_with_the_ceilings():
    launches = _literal_launches(**_CHEAP_LOW)
    assert 1 <= len(launches) <= 2
    assert all(_CHEAP_LOW.items() <= a.items() for a in launches)


def test_literal_limits_without_go_degraded_stamp_neither_key():
    launches = _literal_launches(go_degraded=False)
    assert launches
    assert all(_CEILING_KEYS.isdisjoint(a) for a in launches)


def test_a_launch_cap_of_zero_plans_no_launch():
    assert _literal_launches(launch_cap=0, **_CHEAP_LOW) == []


def test_a_smoke_hold_plans_no_launch_even_when_go_degraded():
    assert _literal_launches(smoke_hold=_HOLD, **_CHEAP_LOW) == []


def test_a_hard_stop_plans_no_launch():
    assert _literal_launches(hard_stop=True, **_CHEAP_LOW) == []
