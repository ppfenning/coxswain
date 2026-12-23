"""A conflicted initiative's `integrate` row is claimed by the real worker and builds its integrate task, instead of
finishing failed with `routing: <initiative> has no phase integrate` (exit 2), a phase no decomposed ticket names.

The machine is `test_phase_lane.py`'s (`lane_machine`): the chair's tick has queued the initiative's phase row. `main`
and `init/ship` then each add `clash.txt` with other text, so merging main into the initiative conflicts, and the
lander's own send-back (`_send_back_initiative`, through the ports `cox lander once` builds) files the integrate task
with its `file_rectify` and moves the landing record to `conflicted`. The next chair tick queues the integrate row and
`cox worker once` claims it. The task's scripted build must land as a commit on the integrate branch, on origin, and
the row must finish.
"""

from __future__ import annotations

from smoke import test_phase_lane as lanes
from smoke.test_lander_lanes import _record
from smoke.test_phase_lane import INIT, INITIATIVE, Worker, _answers, _owner

lane_machine = lanes.lane_machine  # the machine this test requests, as a fixture of this module too

LEASE_S = 48  # `--lease-s`: harness.phase_pick.MIN_LEASE_S
INTEGRATE = "integrate"
INTEGRATE_BRANCH = f"epic/{INITIATIVE}/{INTEGRATE}"
NO_PHASE = f"{INITIATIVE} has no phase {INTEGRATE}"


def _clash(sandbox, repo) -> None:
    """`init/ship` and `main` each add `clash.txt` with other text, pushed: main no longer merges into the initiative."""
    sandbox.git(repo.path, "fetch", "--quiet", "origin")
    for branch in (INIT, "main"):
        sandbox.git(repo.path, "checkout", "--quiet", "-B", branch, f"origin/{branch}")
        (repo.path / "clash.txt").write_text(f"{branch}\n", encoding="utf-8")
        sandbox.git(repo.path, "add", "clash.txt")
        sandbox.git(repo.path, "commit", "--quiet", "-m", f"{branch}: clash.txt")
        sandbox.git(repo.path, "push", "--quiet", "origin", branch)


def _sent_back_by_the_lander(sandbox, repo) -> str:
    """The lander's send-back of the conflict, through the ports `cox lander once` builds: the integrate task it filed."""
    return sandbox.python_json(
        "import argparse, json; from pathlib import Path; from agent_tools import lander, lander_ports; "
        "from agent_tools.cli_route import _courier_profile; from harness import landing_ops as ops; "
        "profile = _courier_profile(argparse.Namespace(profile=None)); "
        "ports = lander_ports.build(Path(str(profile['workspace_dir'])).expanduser(), profile, log=lambda line: None); "
        f"repo = Path({str(repo.path)!r}); "
        f"record, why = ops.start_record(ports.conn, repo, initiative={INITIATIVE!r}, branch={INIT!r}, parent='main', "
        "parent_ref=lander.parent_ref_of(repo, 'main'), now=ports.now()); "
        "assert record is not None, why; "
        "moved = ops.take_parent_forward(ports.conn, repo, initiative=record['initiative'], "
        "parent_ref=lander.parent_ref_of(repo, 'main'), worker=ports.worker, now=ports.now(), fetch=lambda b: None); "
        "assert moved.status == 'conflict', moved; "
        "said = lander._send_back_initiative(ports, record, 'conflict', moved.detail, moved.paths); "
        "print(json.dumps(said[-1].rsplit(' ', 1)[-1]))")


def _chair_tick(sandbox) -> None:
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr


def _run_the_worker_once(sandbox, env, name) -> str:
    worker = Worker(sandbox, env, "once", "--name", name, "--lease-s", str(LEASE_S))
    try:
        worker.proc.wait(timeout=300)
    finally:
        worker.kill()
    return worker.said()


def _integrate_row(sandbox) -> list:
    [rows] = _owner(sandbox, "SELECT state, outcome, reason FROM phase_queue WHERE initiative = %s AND phase = %s",
                    args=(INITIATIVE, INTEGRATE))
    return rows[0]


def test_a_conflicted_initiatives_integrate_task_builds_on_the_integrate_branch(lane_machine):
    sandbox, repo, name, env, _, launchable = lane_machine
    _clash(sandbox, repo)
    task = _sent_back_by_the_lander(sandbox, repo)
    assert _record(sandbox, INITIATIVE)["state"] == "conflicted", _record(sandbox, INITIATIVE)
    launchable.scripted(_answers({task: 1}))  # `build@<task>`, and the phase reviewer's approval
    _chair_tick(sandbox)
    said = _run_the_worker_once(sandbox, env, name)
    row = _integrate_row(sandbox)
    assert f"claimed {INITIATIVE}/{INTEGRATE}" in said and NO_PHASE not in said, said
    assert row[:2] == ["finished", "approved"], (row, said)
    assert sandbox.git(repo.origin, "branch", "--list", INTEGRATE_BRANCH), said
    built = sandbox.git(repo.origin, "log", "--format=%(trailers:key=Cox-Task,valueonly,separator=)",
                        f"{INIT}..{INTEGRATE_BRANCH}")
    assert built.split() == [task], (built, row, said)


SUITES = [{"name": "lint", "cmd": "true"}, {"name": "tools", "cmd": "cd src/tools && pytest -q"},
          {"name": "graphs", "cmd": "cd src/graphs && pytest -q"}, {"name": "cartridges", "cmd": "cd src/cartridges && pytest -q"}]


def _selected_by_a_rectify_build(sandbox, repo) -> dict:
    """The installed harness's check selection for an `integrate` build in `repo`, judged against the parent ref the
    lander takes (`lander.parent_ref_of`): the checks it runs and what it skipped."""
    return sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander; from harness.epic import Ctx; "
        "from harness.epic_build import _build_checks; "
        f"repo = Path({str(repo.path)!r}); suites = {SUITES!r}; "
        "ctx = Ctx(repo=repo, cartridge={'landing_areas': {'checks': suites}}, runner=object(), specs={}, run_id='r1', "
        "date='2026-12-22', max_parallel=1, ledger_path=repo / 'ledger', provider_profile='p', runs_dir=repo / 'runs', "
        f"worktree_root=repo / 'wt', assume=None, fix_attempts=None, initiative_id={INITIATIVE!r}, default_ref='main', "
        "environ={}, parent_ref=lander.parent_ref_of(repo, 'main')); "
        "checks, selection = _build_checks(ctx, repo, 'integrate'); "
        "print(json.dumps({'names': [c['name'] for c in checks], 'skipped': selection['components_skipped'], "
        "'narrowed': selection['narrowed'], 'ref': ctx.parent_ref}))")


def test_a_rectify_build_runs_the_touched_packages_suites_whole_against_the_parent(sandbox, repo):
    def commit(message: str, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = repo.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        sandbox.git(repo.path, "add", "-A")
        sandbox.git(repo.path, "commit", "--quiet", "-m", message)

    commit("packages", {"src/tools/app.py": "NAME = 'app'\n", "src/graphs/gcore.py": "VALUE = 1\n",
                        "src/cartridges/cart.py": "KIND = 'c'\n"})
    sandbox.git(repo.path, "push", "--quiet", "origin", "main")
    sandbox.git(repo.path, "checkout", "--quiet", "-b", INTEGRATE_BRANCH)
    commit("the initiative's own work", {"src/tools/app.py": "NAME = 'tools'\n", "src/graphs/tests/test_new.py": "X = 1\n"})
    sandbox.git(repo.path, "checkout", "--quiet", "main")
    commit("another initiative lands", {"src/cartridges/cart.py": "KIND = 'moved'\n"})  # the parent is ahead
    sandbox.git(repo.path, "push", "--quiet", "origin", "main")
    sandbox.git(repo.path, "checkout", "--quiet", INTEGRATE_BRANCH)
    picked = _selected_by_a_rectify_build(sandbox, repo)
    assert picked == {"names": ["lint", "tools", "graphs"], "skipped": ["src/cartridges"], "ref": "origin/main",
                      "narrowed": {"src/tools": "whole", "src/graphs": "whole"}}, picked
