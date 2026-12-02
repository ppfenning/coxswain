"""A go_degraded verdict plans launches and the launch argv carries the verdict's ceilings; a hold plans none.

Runs the installed packages' own planner and argv builder, which `cox chair run` calls between the pacing verdict
and the launch, then runs the installed `cox route launch epic --dry-run` on that argv, alone and with `--on host-a`.
It does not run `cox chair run`. Nothing is stubbed.
"""

from smoke import plan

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


def _launch_dry_run(sandbox, repo, argv_from_plan: list[str]):
    """The argv the plan built for a launch, run as `cox route launch ... --dry-run` against an initiative in the workspace.

    The plan's argv names no repo, so the sandbox clone is given with `--repo`, as the initiative's own repo would be."""
    argv_from_plan = [*argv_from_plan, "--repo", str(repo.path)]
    initiative = sandbox.write("work/a/initiative.md", "---\nid: a\ntitle: A\n---\n\nBody\n")
    config = sandbox.home / ".config" / "agent-tools"
    # A ceiling tightens a profile that offers tiers; the scripted one offers none, and a dry run runs no harness.
    tiers = "".join(f"  {name}: {model}\n" for name, model in (("cheap", "haiku"), ("standard", "sonnet"), ("deep", "opus")))
    efforts = "".join(f"  {name}: high\n" for name in ("cheap", "standard", "deep"))
    (config / "provider.yaml").write_text(
        f"{plan.provider_profile_text(sandbox.store_url)}command: claude\ntiers:\n{tiers}effort:\n{efforts}", encoding="utf-8"
    )
    profile = config / "profile.yaml"
    host_dir = sandbox.home / "host-a-ws"
    profile.write_text(
        profile.read_text() + f"lane_hosts:\n  - {{name: host-a, ssh: me@host-a, workspace_dir: {host_dir}}}\n", encoding="utf-8"
    )
    assert argv_from_plan[:4] == ["cox", "route", "launch", "epic"]
    return sandbox.cox(*argv_from_plan[1:], "--dry-run", cwd=initiative.parents[2])


def test_the_launch_command_accepts_the_plans_ceilings_locally_and_on_a_lane_host(launchable, repo):
    """`cox route launch` parses the flags `argv_for` appends, and `--on host-a` does not refuse them."""
    sandbox = launchable.sandbox
    local = sandbox.python_json(CODE.format(verdict="go_degraded"))[0]
    done = _launch_dry_run(sandbox, repo, local)
    assert done.returncode == 0, done.stdout + done.stderr
    cut = local.index("--tier-ceiling")
    on_host = _launch_dry_run(sandbox, repo, [*local[:cut], "--on", "host-a", *local[cut:]])
    assert on_host.returncode == 0, on_host.stdout + on_host.stderr
    assert "--tier-ceiling standard --effort-ceiling low" in on_host.stdout, on_host.stdout
