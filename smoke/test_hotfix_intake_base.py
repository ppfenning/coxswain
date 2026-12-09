"""A hotfix intake lands on `main` from a `fix/` branch; an intake with no kind keeps the repository's default and `feat/`.

The team cartridge routes by kind: `landing_areas.base_by_kind: {hotfix: main}`, and `initiative_pr.branch` maps
`develop` to `feat/{name}` and `main` to `fix/{name}`. The repository's origin HEAD is `develop`.

Each intake goes through the installed `cox`, offline (the harness's scripted runner): `cox route launch decompose`
writes the initiative's rows and `cox route export` its file, which carries the intake's `kind`.

Two ways in. `cox route launch epic` with no `--base`: its dry run names the base the epic cuts from. And one tick of
`cox chair run --once`, which launches the epic itself. The chair's launch argv is not recorded anywhere, so the tick
runs with a `cox` ahead of the installed one on PATH that appends its arguments to a file and then execs the installed
command. The case reads the `route launch epic` line the chair sent: `--base` for the hotfix, none for the plain intake.

A real run cuts the initiative branch and starts its landing record, whose parent is the branch the initiative's pull
request targets. The record is read once the run has exited; the run's tasks are not the point here.

The chair's own launch is a real tick of the installed `cox chair run`, whose `launch_epic` passes `--base main` for the
hotfix. `develop` is a commit ahead of `main` there, so the record's cut point, `main`'s tip, is the base the epic's
harness was handed.
"""

from __future__ import annotations

import json
import os
import subprocess
import time

import pytest

from smoke import plan
from smoke.conftest import ROOT, TEAM

psycopg = pytest.importorskip("psycopg")

EXIT_WAIT_S = 180
DECOMPOSE_SKILLS = {**plan.SMOKE_SKILLS, "decompose": "smoke-skills:decompose", "review_adversary": "smoke-skills:review-adversary"}
LANDING = {
    "base_by_kind": {"hotfix": "main"},
    "initiative_pr": {"branch": {"develop": "feat/{name}", "main": "fix/{name}"}},
}


def _routed_by_kind(launchable) -> None:
    """The team cartridge with the routing by kind and the decompose graph's roles bound, and their skills."""
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["landing_areas"] = {**cartridge["landing_areas"], **LANDING}
    arms = {"write_kinds": {"item_create": {"apply_arm": "workstore"}}}
    path.write_text(json.dumps({**cartridge, **arms, "skills": DECOMPOSE_SKILLS}, indent=2) + "\n", encoding="utf-8")
    for relative, body in plan.skill_plugin_files(DECOMPOSE_SKILLS).items():
        (launchable.skills / relative).parent.mkdir(parents=True, exist_ok=True)
        (launchable.skills / relative).write_text(body, encoding="utf-8")


def _develop_is_the_default(sandbox, repo) -> None:
    """`develop`, cut from main and pushed, is origin's HEAD; the clone has it out, clean."""
    sandbox.git(repo.path, "checkout", "--quiet", "-b", "develop")
    sandbox.git(repo.path, "push", "--quiet", "origin", "develop")
    sandbox.git(repo.origin, "symbolic-ref", "HEAD", "refs/heads/develop")
    sandbox.git(repo.path, "remote", "set-head", "origin", "develop")


def _decomposed(launchable, name: str, **intake: str) -> str:
    """Decompose `intake/<name>.md` into the initiative `name`, export it, and return its `initiative.md`."""
    sandbox = launchable.sandbox
    launchable.scripted(json.loads((ROOT / "src" / "graphs" / "fixtures" / "decompose-run.json").read_text(encoding="utf-8")))
    sandbox.write(f"intake/{name}.md", plan.work_item_text({"title": name.title(), "repo": "app", **intake}, f"Fix {name}."))
    for argv in (("route", "import"),
                 ("route", "launch", "decompose", "--idea", f"intake/{name}.md", "--initiative-id", name),
                 ("route", "export")):
        done = sandbox.cox(*argv, cwd=sandbox.workspace, timeout=300)
        assert done.returncode == 0, f"{argv}: " + done.stdout + done.stderr
    return (sandbox.workspace / "work" / name / "initiative.md").read_text(encoding="utf-8")


def _launch(sandbox, name: str, *flags: str):
    return sandbox.cox("route", "launch", "epic", "--initiative", f"work/{name}", "--repo", "~/src/app", *flags,
                       cwd=sandbox.workspace, timeout=300)


def _planned_base(sandbox, name: str) -> str | None:
    """The `--base` of the harness argv a dry-run launch prints; None when the argv has none."""
    done = _launch(sandbox, name, "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr
    argv = next((line.removeprefix("dry-run: ").split() for line in done.stdout.splitlines() if line.startswith("dry-run: ")), [])
    return argv[argv.index("--base") + 1] if "--base" in argv else None


def _wait_exit(pid: int) -> bool:
    deadline = time.monotonic() + EXIT_WAIT_S
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.2)
    return False


def _epic_scripted(launchable) -> None:
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE]))


def _landing_record(launchable, name: str) -> dict:
    """Run the epic for real, wait for it to exit, and return its landing record, read through the lander's store."""
    _epic_scripted(launchable)
    done = _launch(launchable.sandbox, name)
    assert done.returncode == 0, done.stdout + done.stderr
    return _record_of_run(launchable, name, done.stdout)


def _record_of_run(launchable, name: str, launched: str) -> dict:
    """The landing record of the run a launch's output names (`run <id>`), read once that run has exited."""
    sandbox = launchable.sandbox
    # The decompose took the initiative's first run id; the launch names its own.
    run_id = next((line.removeprefix("run ") for line in launched.splitlines() if line.startswith("run ")), None)
    assert run_id, launched
    return _read_record(sandbox, run_id, name)


def _read_record(sandbox, run_id: str, name: str) -> dict:
    """Wait for the run `run_id` to exit and return the initiative's landing record, read through the lander's store."""
    runs = sandbox.workspace / "runs"
    pid = int((runs / f"{run_id}.pid").read_text(encoding="utf-8"))
    assert _wait_exit(pid), f"the harness (pid {pid}) was still running after {EXIT_WAIT_S}s"
    record = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import landing_store as ls; "
        f"print(json.dumps(ls.get_record(lander_ports.connect(Path({str(runs)!r})), {name!r})))")
    log = (runs / f"{run_id}.log").read_text(encoding="utf-8")
    assert isinstance(record, dict), f"no landing record for {name}; the run's log:\n{log[-3000:]}"
    return record


SHIM = """#!/bin/sh
printf '%s\\n' "$*" >> "{log}"
exec "{real}" "$@"
"""


def _chair_tick(launchable, name: str, **intake: str) -> tuple[list[str], str]:
    """Decompose `name`, run one chair tick that launches its epic; the `route launch epic` line the chair sent, and the run id."""
    sandbox = launchable.sandbox
    _decomposed(launchable, name, **{"repo": "~/src/app", **intake})  # the repo as the chair's launch reads it from the initiative's row
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE]))
    shim_dir = sandbox.home / "shim"
    shim_dir.mkdir(exist_ok=True)
    log, shim = shim_dir / "cox.log", shim_dir / "cox"
    shim.write_text(SHIM.format(log=log, real=sandbox.install.cox), encoding="utf-8")
    shim.chmod(0o755)
    runs = sandbox.workspace / "runs"
    before = {p.name for p in runs.glob(f"{name}-*.pid")}
    env = {**sandbox.env, "PATH": f"{shim_dir}{os.pathsep}{sandbox.env['PATH']}"}
    tick = subprocess.run([str(shim), "chair", "run", "--once"], env=env, cwd=sandbox.home, capture_output=True, text=True, timeout=300)
    why = tick.stdout + tick.stderr
    assert tick.returncode == 0, why
    sent = [line.split() for line in log.read_text(encoding="utf-8").splitlines()
            if line.startswith("route launch epic") and f"work/{name}" in line.split()]
    assert len(sent) == 1, f"{sent}\n{why}"
    started = sorted({p.name for p in runs.glob(f"{name}-*.pid")} - before)
    assert len(started) == 1, f"{started}\n{why}"
    return sent[0], started[0].removesuffix(".pid")


@pytest.mark.parametrize(("name", "intake", "base"), [("hot", {"kind": "hotfix"}, "main"), ("plain", {}, None)], ids=["hotfix", "plain"])
def test_a_chair_tick_launches_a_hotfix_with_base_main_and_a_plain_intake_with_none(launchable, repo, name, intake, base):
    sandbox = launchable.sandbox
    _develop_is_the_default(sandbox, repo)
    _routed_by_kind(launchable)
    argv, run_id = _chair_tick(launchable, name, **intake)
    if base is None:
        assert "--base" not in argv, argv
    else:
        assert argv[argv.index("--base") + 1] in (base, f"origin/{base}"), argv
    record = _read_record(sandbox, run_id, name)
    expected = ("fix/hot", "main") if base else ("feat/plain", "develop")
    assert (record["branch"], record["parent"]) == expected, record


def test_a_hotfix_intake_cuts_a_fix_branch_from_main_and_an_intake_with_no_kind_keeps_develop(launchable, repo):
    sandbox = launchable.sandbox
    _develop_is_the_default(sandbox, repo)
    _routed_by_kind(launchable)

    assert plan.front_matter(_decomposed(launchable, "hot", kind="hotfix")).get("kind") == "hotfix"
    assert "kind" not in plan.front_matter(_decomposed(launchable, "plain"))

    assert _planned_base(sandbox, "hot") == "origin/main"
    assert _planned_base(sandbox, "plain") == "origin/develop"

    hot = _landing_record(launchable, "hot")
    assert (hot["branch"], hot["parent"]) == ("fix/hot", "main"), hot
    plain = _landing_record(launchable, "plain")
    assert (plain["branch"], plain["parent"]) == ("feat/plain", "develop"), plain


def _chair_launch_output(sandbox, name: str) -> str:
    """The output of the `launch_epic` a real tick of the installed chair ran for `name`, as its action row records it."""
    done = sandbox.cox("chair", "run", "--once", timeout=300)
    assert done.returncode == 0 and f"launched: launch_epic:{name}" in done.stdout, done.stdout + done.stderr
    rows = [json.loads(line) for line in (sandbox.workspace / "runs" / "chair.actions.jsonl").read_text(encoding="utf-8").splitlines()]
    row = next((r for r in rows if r.get("kind") == "launch_epic" and r.get("initiative") == name), None)
    assert row is not None and row["status"] == "done", rows
    return row["reason"]


def test_the_chairs_own_launch_cuts_a_hotfix_from_mains_tip_onto_a_fix_branch(launchable, repo):
    sandbox = launchable.sandbox
    _develop_is_the_default(sandbox, repo)
    sandbox.git(repo.path, "commit", "--quiet", "--allow-empty", "-m", "develop moves past main")
    sandbox.git(repo.path, "push", "--quiet", "origin", "develop")
    main_tip = sandbox.git(repo.path, "rev-parse", "origin/main")
    assert main_tip != sandbox.git(repo.path, "rev-parse", "origin/develop")
    _routed_by_kind(launchable)
    _decomposed(launchable, "hot", kind="hotfix", repo="~/src/app")  # the chair launches on the initiative's own `repo:`

    _epic_scripted(launchable)
    hot = _record_of_run(launchable, "hot", _chair_launch_output(sandbox, "hot"))
    assert (hot["branch"], hot["parent"], hot["base_sha"]) == ("fix/hot", "main", main_tip), hot
