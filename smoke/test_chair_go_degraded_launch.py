"""A go_degraded verdict plans launches and the launch argv carries the verdict's ceilings; a hold plans none.

Runs the installed packages' own planner and argv builder, the two steps `cox chair run` takes between the pacing
verdict and the `cox route launch epic` it starts. Nothing is stubbed.
"""

CODE = """import json
from datetime import UTC, datetime
from agent_tools import pacing
from agent_tools.chair_exec_land import argv_for
from agent_tools.chair_facts import limits_facts
from agent_tools.chair_plan import plan_tick

policy = pacing.Policy(pace_thresholds=(1.2, 1.5, 2.0), tier_ladder=("deep", "standard", "cheap"),
                       effort_ladder=("high", "low"), min_headroom_usd=1.0)
assessment = pacing.Assessment(0.2, 0.5, 20.0, 10.0, {verdict!r}, "standard", "low", None, "literal")
initiative = {{"id": "a", "repo": "repo-a", "started": False, "ready_tasks": [{{"id": "a-t", "needs": []}}], "landed": set()}}
facts = {{
    "lease": {{"holder": "a", "host": "h", "epoch": 7, "mine": True, "released": False, "stale": False}},
    "limits": limits_facts(assessment, policy, None, 2),
    "dispatch": {{"max_in_flight": 5, "live_runs": 0, "hosts": []}},
    "approved": [], "initiatives": [initiative], "quarantines": [], "intake": [], "work_store_ready": True,
    "sources_configured": True, "remote_unfetched": {{}}, "run_exited": {{}}, "schema_deaths": {{}}, "lost_runs": {{}},
    "last_housekeeping_at": None, "housekeeping_hours": 24.0, "stale_days": 7, "stale_candidates": [],
    "stall_candidates": [], "home": {{}},
}}
plan = plan_tick(facts, datetime(2026, 10, 12, 12, 0, tzinfo=UTC))
print(json.dumps([argv_for(a) for a in plan if a["kind"] == "launch_epic"]))
"""


def test_a_go_degraded_plan_launches_with_the_ceilings_on_the_argv(sandbox):
    argvs = sandbox.python_json(CODE.format(verdict="go_degraded"))
    assert len(argvs) == 1, argvs
    argv = argvs[0]
    assert argv[argv.index("--tier-ceiling") + 1] == "standard", argv
    assert argv[argv.index("--effort-ceiling") + 1] == "low", argv


def test_a_hold_plan_launches_nothing(sandbox):
    assert sandbox.python_json(CODE.format(verdict="hold")) == []
