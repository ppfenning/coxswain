from datetime import UTC, datetime

import pytest

from agent_tools import pacing
from agent_tools.chair_exec_land import argv_for
from agent_tools.chair_facts import limits_facts
from agent_tools.chair_plan import plan_tick
from agent_tools.chair_types import Facts
from agent_tools.route_plan import fit_ceilings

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


def test_a_go_degraded_verdict_without_ceilings_plans_launches_that_carry_neither():
    facts = _facts("go_degraded")
    facts["limits"] = {k: v for k, v in facts["limits"].items() if k not in _CEILING_KEYS}  # type: ignore[assignment]
    launches = [a for a in plan_tick(facts, _NOW) if a["kind"] == "launch_epic"]
    assert len(launches) == _LANES and all(_CEILING_KEYS.isdisjoint(a) for a in launches)


@pytest.mark.parametrize("action", [{"kind": "launch_epic", "initiative": "x"}, {"kind": "rescue", "initiative": "x", "task_id": "t"}])
def test_a_launch_argv_without_ceilings_passes_neither_flag(action):
    argv = argv_for(action)  # type: ignore[arg-type]
    assert "--tier-ceiling" not in argv and "--effort-ceiling" not in argv and "--fit-ceilings" not in argv


def test_every_planned_go_degraded_launch_argv_passes_the_ceilings_and_fit_ceilings():
    for action in _launches("go_degraded"):
        argv = argv_for(action)  # type: ignore[arg-type]
        assert argv is not None
        assert argv[argv.index("--tier-ceiling") + 1] == "standard" and argv[argv.index("--effort-ceiling") + 1] == "low"
        assert "--fit-ceilings" in argv


def test_the_policys_tier_ceiling_fits_a_profile_that_tops_out_below_it():
    profile = {"tiers": {"cheap": "haiku", "standard": "sonnet"}, "effort": {"cheap": "low", "standard": "high"}}
    assert fit_ceilings(profile, "deep", "low") == ("standard", "low")
    assert fit_ceilings(profile, "cheap", "high") == ("cheap", "high")


def test_a_profile_declaring_no_tiers_or_effort_fits_to_no_ceiling():
    assert fit_ceilings({"command": "claude"}, "standard", "low") == (None, None)
    assert fit_ceilings({"tiers": {"deep": "opus"}}, "standard", "low") == ("standard", None)
    assert fit_ceilings({"tiers": {"deep": "opus"}, "effort": {"deep": "high"}}, None, None) == (None, None)
