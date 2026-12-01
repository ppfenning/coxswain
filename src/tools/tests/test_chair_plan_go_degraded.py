from datetime import UTC, datetime

import pytest

from agent_tools import pacing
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


def _limits(verdict: str) -> dict:
    assessment = pacing.Assessment(0.2, 0.5, 20.0, 10.0, verdict, "standard", "low", None, "literal")
    return limits_facts(assessment, _POLICY, None, _LANES)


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


@pytest.mark.parametrize("verdict", ["go", "go_degraded"])
def test_a_launching_verdict_plans_launches_up_to_the_lane_cap(verdict):
    assert len(_launches(verdict)) == _LANES


@pytest.mark.parametrize("verdict", ["hold", "stop"])
def test_hold_and_stop_plan_no_launches(verdict):
    assert _launches(verdict) == []


def test_go_degraded_launches_carry_the_verdicts_ceilings():
    assert {(a["tier_ceiling"], a["effort_ceiling"]) for a in _launches("go_degraded")} == {("standard", "low")}


def test_go_launches_carry_no_ceilings():
    assert all("tier_ceiling" not in a and "effort_ceiling" not in a for a in _launches("go"))
