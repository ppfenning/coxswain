"""`cox chair run --once` under a go_degraded verdict launches the epic at the verdict's ceilings; under a stop it launches none.

The pacing verdict is the real one: a cached ccusage block and the profile's `window_ceiling_usd` are read by the tick
as `cox usage assess` reads them. The tick plans the launch, runs the installed `cox route launch` on it, and that
command records the ceilings it was given in the run's `<run>.ceiling.json`. Nothing is stubbed.
"""

import datetime
import json
import os
import time

from smoke import plan

PROFILE = ".config/agent-tools/profile.yaml"
PROVIDER = ".config/agent-tools/provider.yaml"
CCUSAGE_CACHE = ".ccusage-block.json"  # usage_window._CCUSAGE_CACHE_FILE


def _spend(sandbox, cost_usd: float, offered: int = 3) -> None:
    """A window two hours into five that has spent `cost_usd` of a $250 ceiling: $140 is go_degraded, $240 is hold, $249 is stop (0.99 of the ceiling)."""
    now = datetime.datetime.now(datetime.UTC)
    block = {
        "isActive": True,
        "startTime": (now - datetime.timedelta(hours=2)).isoformat(),
        "endTime": (now + datetime.timedelta(hours=3)).isoformat(),
        "costUSD": cost_usd,
    }
    (sandbox.workspace / "runs" / CCUSAGE_CACHE).write_text(json.dumps({"at": now.isoformat(), "blocks": {"blocks": [block]}}), encoding="utf-8")
    profile = sandbox.home / PROFILE
    profile.write_text(profile.read_text(encoding="utf-8") + "spend:\n  window_ceiling_usd: 250\n", encoding="utf-8")
    # `offered` tiers of the provider profile, cheapest first; 0 leaves the profile declaring no tiers or efforts.
    provider = sandbox.home / PROVIDER
    tiers = "".join(f"  {name}: {model}\n" for name, model in (("cheap", "haiku"), ("standard", "sonnet"), ("deep", "opus"))[:offered])
    efforts = "".join(f"  {name}: {effort}\n" for name, effort in (("cheap", "low"), ("standard", "high"), ("deep", "high"))[:offered])
    if offered:
        provider.write_text(provider.read_text(encoding="utf-8") + f"tiers:\n{tiers}effort:\n{efforts}", encoding="utf-8")


def _ready_initiative(launchable) -> None:
    """One initiative with one ready task, launchable by the tick, and the scripted answers of the run it starts."""
    sandbox = launchable.sandbox
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE]))
    sandbox.write("work/ship/initiative.md", plan.work_item_text({"id": "ship", "title": "Ship", "repo": "~/src/app"}, "Ship it."))
    fields = {"state": "ready", "title": "Task t1", "id": "t1", "phase": "p1", "repo": "app"}
    sandbox.write("work/ship/p1/t1.md", plan.work_item_text(fields, "Task t1 body"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr


def _wait_for_runs_to_end(runs, seconds: float = 300) -> None:
    """The launched run's process gone, so the sandbox is not removed from under it."""
    deadline = time.monotonic() + seconds
    for pid_file in runs.glob("ship-*.pid"):
        pid = int(pid_file.read_text(encoding="utf-8"))
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.2)


def test_a_go_degraded_tick_launches_the_epic_at_the_verdicts_ceilings(launchable, repo):
    sandbox = launchable.sandbox
    _ready_initiative(launchable)
    _spend(sandbox, 140.0)
    assessed = json.loads(sandbox.cox("usage", "assess", "--json", "--runs-dir", str(sandbox.workspace / "runs")).stdout)
    assert (assessed["verdict"], assessed["tier_ceiling"], assessed["effort_ceiling"]) == ("go_degraded", "standard", "high"), assessed
    tick = sandbox.cox("chair", "run", "--once", timeout=300)
    runs = sandbox.workspace / "runs"
    ceilings = sorted(runs.glob("ship-*.ceiling.json"))
    why = tick.stdout + tick.stderr + "\n" + json.dumps([p.name for p in runs.iterdir()])
    _wait_for_runs_to_end(runs)
    assert tick.returncode == 0, why
    assert [p.name for p in ceilings] == ["ship-1.ceiling.json"], why
    applied = json.loads(ceilings[0].read_text(encoding="utf-8"))["applied"]
    assert applied == {"tier": assessed["tier_ceiling"], "effort": assessed["effort_ceiling"]}, why


def _tick_applied(launchable, offered: int) -> tuple[dict, str]:
    """A go_degraded tick against a provider profile that offers `offered` tiers: the ceilings the launch applied, and the tick's output."""
    sandbox = launchable.sandbox
    _ready_initiative(launchable)
    _spend(sandbox, 140.0, offered)
    tick = sandbox.cox("chair", "run", "--once", timeout=300)
    runs = sandbox.workspace / "runs"
    why = tick.stdout + tick.stderr + "\n" + json.dumps([p.name for p in runs.iterdir()])
    _wait_for_runs_to_end(runs)
    assert tick.returncode == 0, why
    assert [p.name for p in sorted(runs.glob("ship-*.ceiling.json"))] == ["ship-1.ceiling.json"], why
    return json.loads((runs / "ship-1.ceiling.json").read_text(encoding="utf-8"))["applied"], why


def test_a_go_degraded_tick_on_a_provider_profile_that_declares_no_tiers_launches_undegraded_and_records_it(launchable, repo):
    applied, why = _tick_applied(launchable, 0)
    assert applied == {"tier": None, "effort": None}, why  # nothing degrades: the run uses the profile's default model
    record = json.loads((launchable.sandbox.workspace / "runs" / "ship-1.ceiling.json").read_text(encoding="utf-8"))
    assert "ceiling not applied as asked" in record["unapplied"], why


def test_a_go_degraded_tick_launches_at_the_top_of_a_profile_below_the_verdicts_ceiling(launchable, repo):
    applied, why = _tick_applied(launchable, 1)  # the verdict's tier ceiling is standard; this profile tops out at cheap
    assert applied == {"tier": "cheap", "effort": "low"}, why


def test_a_stop_tick_launches_nothing(launchable, repo):
    sandbox = launchable.sandbox
    _ready_initiative(launchable)
    _spend(sandbox, 249.0)
    runs = sandbox.workspace / "runs"
    assessed = json.loads(sandbox.cox("usage", "assess", "--json", "--runs-dir", str(runs)).stdout)
    assert assessed["verdict"] == "stop", assessed
    tick = sandbox.cox("chair", "run", "--once", timeout=300)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    assert list(runs.glob("ship-*.launched.json")) == [], tick.stdout
    assert "not launched ship: paced against the weekly target" in tick.stdout, tick.stdout  # the planner withheld the launch, not a failed tick
