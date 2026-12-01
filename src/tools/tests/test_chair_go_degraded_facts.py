import pytest

from agent_tools import pacing
from agent_tools.chair_facts import limits_facts

POLICY = pacing.Policy(
    pace_thresholds=(1.2, 1.5, 2.0),
    tier_ladder=("deep", "standard", "cheap"),
    effort_ladder=("high", "low"),
    min_headroom_usd=1.0,
)
CEILING_KEYS = {"tier_ceiling", "effort_ceiling"}


def _limits(verdict: str) -> dict:
    assessment = pacing.Assessment(0.2, 0.5, 20.0, 10.0, verdict, "standard", "low", None, "literal")
    return limits_facts(assessment, POLICY, None, 4)


def test_go_degraded_carries_the_assessments_ceilings_and_a_launch_cap():
    limits = _limits("go_degraded")
    assert (limits["tier_ceiling"], limits["effort_ceiling"]) == ("standard", "low")
    assert limits["launch_cap"] > 0
    assert limits["go_degraded"] is True


def test_go_carries_no_ceilings_and_the_scaled_cap():
    limits = _limits("go")
    assert CEILING_KEYS.isdisjoint(limits)
    assert limits["launch_cap"] == 4


@pytest.mark.parametrize("verdict", ["hold", "stop"])
def test_hold_and_stop_carry_no_ceilings_and_no_launches(verdict):
    limits = _limits(verdict)
    assert CEILING_KEYS.isdisjoint(limits)
    assert limits["launch_cap"] == 0
