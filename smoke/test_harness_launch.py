"""The harness, started the way a person starts it: `cox route launch epic` -> `<harness_dir>/shell.py` ->
`harness.cli.main` -> `_run_graph` -> `run_epic`, detached, under the install's interpreter and the environment
cox builds for it (`route.child_env`), against real git and the test's Postgres.

Every node of a graph is a model call. The provider profile names the harness's own offline runner
(`runner: scripted`, `harness.runners._scripted`), which replays canned answers by role; nothing else is stood in for.
cox resolves the profile, places the lane, builds the argv and the child environment and starts the harness; the
harness resolves the team cartridge and its skills, applies the patch in a real worktree, runs the cartridge's check
there, gates, merges onto the phase branch, pushes and records the run in the store. The lifecycle test runs the
harness's entry point directly, with the `--scripted` flag, for the generic single-graph branch of `_run_graph`.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from smoke import plan
from smoke.conftest import TEAM, wait_exit

pytest.importorskip("psycopg")

INITIATIVE, TASK, NOTE = "ship", "t1", plan.SMOKE_NOTE
SUMMARY = "epic {run}: 1 phase(s) complete, 0 partial, 0 blocked, 0 awaiting land, 0 task(s) quarantined"


def _filed(sandbox) -> None:
    sandbox.file_initiative(INITIATIVE, TASK, "Ship the note.", "Add the note", f"Add {NOTE} holding ok.")


def _responses(launchable):
    return launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE]))


def _steps(sandbox, run_id: str) -> list[dict]:
    """The run's step_results rows, through `harness.store_cli steps list`."""
    done = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "steps", "list", run_id)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# The epic driver's own save (`epic_records.save_task_result`), against the run's store, of the result file the run
# saved: what a resumed or retried save does.
_SAVE_AGAIN = """import json, sys
from pathlib import Path
from harness.epic import Ctx, save_task_result
from harness.resume import load_result
from harness.store_migrate import open_store
from harness.store_write import Store
url, runs, run_id, initiative, phase, task = sys.argv[1:7]
conn = open_store(url, "2026-11-20T00:00:00Z")
ctx = Ctx(repo=Path(runs), cartridge={}, runner=None, specs={}, run_id=run_id, date="2026-11-20", max_parallel=1,
          ledger_path=Path(runs) / "ledger", provider_profile="p", runs_dir=Path(runs), worktree_root=Path(runs),
          assume=None, fix_attempts=None, initiative_id=initiative, default_ref="main", environ={}, store=Store(conn))
save_task_result(ctx, load_result(Path(runs), run_id, phase, task), phase=phase, task=task)
conn.close()
print(json.dumps(True))
"""


def _save_again(sandbox, run_id: str) -> None:
    done = subprocess.run(
        [str(sandbox.install.python), "-c", _SAVE_AGAIN, sandbox.store_url, str(sandbox.workspace / "runs"), run_id,
         INITIATIVE, "p1", TASK],
        env=sandbox.env, cwd=sandbox.home, capture_output=True, text=True, timeout=120, check=False,
    )
    assert done.returncode == 0, done.stderr


def _registered_worktrees(sandbox, repo) -> list[str]:
    listing = sandbox.git(repo.path, "worktree", "list", "--porcelain")
    return [line.removeprefix("worktree ") for line in listing.splitlines() if line.startswith("worktree ")]


def _launched(sandbox, run_id: str) -> str:
    """`cox route launch epic` from the workspace; waits for the detached harness to exit and returns its log."""
    launch, log = sandbox.launch_epic(INITIATIVE, run_id)
    assert f"run {run_id}" in launch.stdout.splitlines(), launch.stdout
    launched = sandbox.workspace / "runs" / f"{run_id}.launched.json"
    assert json.loads(launched.read_text(encoding="utf-8"))["initiative"] == INITIATIVE
    assert log.startswith(f"graph started: {run_id}\n"), log[:2000]
    return log


def _scripted_epic(launchable, check_cmd: str, tasks: tuple[str, ...]) -> None:
    """Initiative `ship`, one task per phase p1, p2, ... each needing the one before, built by scripted answers.

    The cartridge's checks become the lane probe plus `check_cmd`, run as the check named `main-moves`."""
    sandbox = launchable.sandbox
    cartridge_path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(cartridge_path.read_text(encoding="utf-8"))
    cartridge["landing_areas"]["checks"] = [{"name": "lane-probe", "cmd": f"command -v {plan.LANE_PROBE}"},
                                            {"name": "main-moves", "cmd": check_cmd}]
    cartridge_path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the notes."))
    for n, (earlier, task) in enumerate(zip(("", *tasks), tasks, strict=False), start=1):
        fields = {"id": task, "title": f"Add note {task}", "state": "ready", "phase": f"p{n}", "repo": "app",
                  **({"needs": f"[{earlier}]"} if earlier else {})}
        sandbox.write(f"work/{INITIATIVE}/p{n}/{task}.md", plan.work_item_text(fields, f"Add notes/{task}.txt."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    answers = plan.scripted_epic_responses(plan.new_file_patch("notes/t1.txt", "ok"), ["notes/t1.txt"])
    for task in tasks:
        patch = plan.new_file_patch(f"notes/{task}.txt", "ok")
        answers[f"build@{task}"] = {"patch": patch, "summary": "built", "files_touched": [f"notes/{task}.txt"], "commands_run": []}
    launchable.scripted(answers)


def test_cox_route_launch_runs_an_epic_offline_and_its_phase_lands_on_main(launchable, repo):
    sandbox = launchable.sandbox
    _filed(sandbox)
    _responses(launchable)
    log = _launched(sandbox, "ship-1")
    assert SUMMARY.format(run="ship-1") in log, log[-3000:]
    # The checks ran in the build worktree under the environment `route.child_env` built: the repo's venv, then the
    # harness bin, first on PATH, and the run's trace dir set (the `lane-probe` check needs the first; `lane-env`
    # wrote the rest).
    env = plan.lane_env_lines(launchable.lane_env_file.read_text(encoding="utf-8"))
    assert env is not None, launchable.lane_env_file.read_text(encoding="utf-8")
    trace, path = env
    assert trace == str(sandbox.workspace / "runs" / "ship-1-trace")
    assert path.startswith(f"{repo.path}/.venv/bin:{sandbox.install.bin}:"), path

    # the phase branch carries the built file, on this clone and on origin; the build worktree is gone
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:{NOTE}") == "ok"
    assert sandbox.git(repo.origin, "rev-parse", f"epic/{INITIATIVE}/p1") == sandbox.git(repo.path, "rev-parse", f"epic/{INITIATIVE}/p1")
    assert _registered_worktrees(sandbox, repo) == [str(repo.path)]
    row = sandbox.store_row(INITIATIVE, TASK)
    assert (row["state"], row["updated_by"]) == ("approved", "epic-driver:ship-1")
    run = sandbox.run_row("ship-1")
    assert run is not None and (run["status"], run["team"], run["runner"]) == ("ok", "smoke", "scripted"), run
    assert run["ended_at"], run

    # the run wrote one step row per step its task finished, read through the store's own CLI; saving the task's
    # result again, through the driver's own save, adds none
    steps = _steps(sandbox, "ship-1")
    kinds = [s["kind"] for s in steps]
    assert all(kinds.count(k) == 1 for k in ("plan", "build", "review", "checks")), steps
    assert {(s["initiative"], s["phase"], s["task_id"]) for s in steps} == {(INITIATIVE, "p1", TASK)}, steps
    assert all(s["ok"] == 1 for s in steps if s["kind"] in ("build", "review", "checks")), steps
    _save_again(sandbox, "ship-1")
    _save_again(sandbox, "ship-1")
    assert _steps(sandbox, "ship-1") == steps

    # the land the run's summary names, through the local forge the bare origin gets
    land = sandbox.cox("runs", "land", "ship-1", "--repo", "~/src/app", "--task", TASK, "--gate", "full", "--apply",
                       timeout=300)
    assert land.returncode == 0, land.stdout + land.stderr
    assert sandbox.git(repo.origin, "show", f"main:{NOTE}") == "ok"
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "done"


def test_cox_route_launch_holds_a_task_whose_run_record_is_unreadable_and_writes_the_hold_reason(launchable):
    sandbox = launchable.sandbox
    _filed(sandbox)
    _responses(launchable)
    # An earlier run left a task record that is not JSON: the driver cannot count or resume from it, so it holds the
    # task for a person through `hold_task` (the attempts path of `epic_phase`) instead of building it.
    record = sandbox.workspace / "runs" / f"{INITIATIVE}-0" / "tasks" / "p1" / f"{TASK}.json"
    record.parent.mkdir(parents=True)
    record.write_text("not json", encoding="utf-8")
    log = _launched(sandbox, f"{INITIATIVE}-1")
    assert f"attempts: {TASK} held for a person: needs you:" in log, log[-3000:]
    assert "the hold was not written" not in log, log[-3000:]
    row = sandbox.store_row(INITIATIVE, TASK)
    assert row["state"] == "blocked", row
    assert row["extra"]["hold_reason"].startswith("needs you:"), row


LEVEL_WORKERS_VAR, CAPACITY, PARALLEL, CORES = "COX_LANE_CAPACITY", 1, 3, 12


@pytest.mark.parametrize(("stated", "printed_workers"), [(True, 12), (False, 4)], ids=["capacity-stated", "no-capacity"])
def test_an_epic_level_check_prints_the_gate_share_or_the_task_share_without_a_capacity(launchable, repo, stated, printed_workers):
    """On a machine pinned to 12 cores (PYTHON_CPU_COUNT, which `os.cpu_count()` reads), the level check runs alone,
    so a capacity of 1 gives it all 12, where a task check gets 4 (3 parallel tasks); with none stated it gets 4."""
    sandbox = launchable.sandbox
    sandbox.env["PYTHON_CPU_COUNT"] = str(CORES)
    path = launchable.cartridges / TEAM / "cartridge.yaml"  # only this test needs the level check
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["landing_areas"]["level_checks"] = list(plan.level_checks(str(sandbox.home / "level-workers.txt")))
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    provider = sandbox.home / ".config" / "agent-tools" / "provider.yaml"
    provider.write_text(provider.read_text(encoding="utf-8") + f"max_parallel: {PARALLEL}\n", encoding="utf-8")
    # `cox route launch epic` states its own capacity unless the variable is set, even empty.
    sandbox.env[LEVEL_WORKERS_VAR] = str(CAPACITY) if stated else ""
    sandbox.env.pop("PYTEST_XDIST_AUTO_NUM_WORKERS", None)
    _filed(sandbox)
    _responses(launchable)
    assert SUMMARY.format(run="ship-1") in _launched(sandbox, "ship-1")
    printed = (sandbox.home / "level-workers.txt").read_text(encoding="utf-8").strip()
    assert printed == f"workers=[{printed_workers}]", printed


def test_a_run_whose_runner_cannot_be_built_ends_in_error_and_frees_its_lease(launchable, repo):
    sandbox = launchable.sandbox
    _filed(sandbox)
    # No answers file yet: the harness takes its lease ("graph started"), then the scripted runner cannot load. cox
    # reports the start when it sees that line first, or the failure when the process has already exited.
    assert not launchable.answers.exists()
    launch = sandbox.cox("route", "launch", "epic", "--initiative", f"work/{INITIATIVE}", "--repo", "~/src/app",
                         cwd=sandbox.workspace)
    assert launch.returncode in (0, 1), launch.stdout + launch.stderr
    runs = sandbox.workspace / "runs"
    if launch.returncode == 0:
        assert wait_exit(int((runs / "ship-1.pid").read_text(encoding="utf-8")))
    else:
        assert "routing: launch failed: FileNotFoundError" in launch.stdout, launch.stdout
    log = (runs / "ship-1.log").read_text(encoding="utf-8")
    assert log.startswith("graph started: ship-1\n") and str(launchable.answers) in log, log[-2000:]
    ended = sandbox.run_row("ship-1")
    assert ended is not None and ended["status"] == "error" and ended["ended_at"], ended
    # the dead run released `runs:ship`: the next launch is not refused, and runs to completion
    _responses(launchable)
    assert SUMMARY.format(run="ship-2") in _launched(sandbox, "ship-2")


def test_a_single_graph_checks_its_patch_in_a_worktree_of_the_repo_and_records_the_run(launchable, repo):
    sandbox = launchable.sandbox
    result = sandbox.home / "life-1.result.json"
    argv = [str(sandbox.install.python), str(sandbox.install.root / "shell.py"), "lifecycle",
            *launchable.harness_flags(), "--run-id", "life-1", "--ticket", f"Add {NOTE} holding ok",
            "--repo", str(repo.path), "--scripted", str(_responses(launchable)), "--result-out", str(result)]
    done = launchable.run(argv, cwd=sandbox.workspace, repo=repo.path, run_id="life-1")
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    assert f"patch applied in {launchable.worktrees / 'life-1'}" in done.stdout
    assert "recorded life-1: 0 auto-applied, 1 gated decision(s), 1 proposal(s)" in done.stdout

    record = json.loads(result.read_text(encoding="utf-8"))
    assert record["change_facts"]["patch_ok"] is True
    # the cartridge's check ran in the worktree, against the applied file
    assert [(c["name"], c["passed"]) for c in record["checks"]] == [
        ("note", True), ("lane-probe", True), ("lane-env", True)], record.get("checks")
    assert [p["kind"] for p in record["proposals"]] == ["draft_pr_create"]
    assert not (launchable.worktrees / "life-1").exists()
    assert _registered_worktrees(sandbox, repo) == [str(repo.path)]
    run = sandbox.run_row("life-1")
    assert run is not None and (run["status"], run["runner"]) == ("ok", "scripted") and run["ended_at"], run
