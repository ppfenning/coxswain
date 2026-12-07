"""A hotfix intake lands on `main` from a `fix/` branch; an intake with no kind keeps the repository's default and `feat/`.

The team cartridge routes by kind: `landing_areas.base_by_kind: {hotfix: main}`, and `initiative_pr.branch` maps
`develop` to `feat/{name}` and `main` to `fix/{name}`. The repository's origin HEAD is `develop`.

Each intake goes the way the chair takes it, through the installed `cox`, offline (the harness's scripted runner):
`cox route launch decompose` writes the initiative's rows and `cox route export` its file, which carries the intake's
`kind`; then `cox route launch epic` with no `--base`. Its dry run names the base the epic cuts from. A dry-run tick of
`cox chair run` names the `--base` the chair's own launch would pass, from the cartridge's map it reads itself: `main`
for the hotfix, none for the other, which then cuts from the default. A real run cuts the initiative branch and starts
its landing record, whose parent is the branch the initiative's pull request targets. The record is read once the run has
exited; the run's tasks are not the point here.
"""

from __future__ import annotations

import json
import os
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


def _chair_would(sandbox) -> list[str]:
    """The items of the `would:` segment a dry-run tick of the installed chair prints: `launch_epic:<name>@<base>` when its
    launch argv would carry `--base <base>`. The base is the chair's own resolver's, fed the cartridge's map by `cox chair`."""
    done = sandbox.cox("chair", "run", "--once", "--dry-run", timeout=180)
    lines = [line for line in done.stdout.splitlines() if " | " in line]
    assert done.returncode == 0 and lines, done.stdout + done.stderr
    part = next((p for p in lines[-1].split(" | ") if p.startswith("would:")), "would:")
    return [w.strip() for w in part.removeprefix("would:").split(",") if w.strip()]


def _wait_exit(pid: int) -> bool:
    deadline = time.monotonic() + EXIT_WAIT_S
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.2)
    return False


def _landing_record(launchable, name: str) -> dict:
    """Run the epic for real, wait for it to exit, and return its landing record, read through the lander's store."""
    sandbox = launchable.sandbox
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE]))
    done = _launch(sandbox, name)
    assert done.returncode == 0, done.stdout + done.stderr
    # The decompose took the initiative's first run id; the launch names its own.
    run_id = next((line.removeprefix("run ") for line in done.stdout.splitlines() if line.startswith("run ")), None)
    assert run_id, done.stdout
    runs = sandbox.workspace / "runs"
    pid = int((runs / f"{run_id}.pid").read_text(encoding="utf-8"))
    assert _wait_exit(pid), f"the harness (pid {pid}) was still running after {EXIT_WAIT_S}s"
    record = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import landing_store as ls; "
        f"print(json.dumps(ls.get_record(lander_ports.connect(Path({str(runs)!r})), {name!r})))")
    log = (runs / f"{run_id}.log").read_text(encoding="utf-8")
    assert isinstance(record, dict), f"no landing record for {name}; the run's log:\n{log[-3000:]}"
    return record


def test_a_hotfix_intake_cuts_a_fix_branch_from_main_and_an_intake_with_no_kind_keeps_develop(launchable, repo):
    sandbox = launchable.sandbox
    _develop_is_the_default(sandbox, repo)
    _routed_by_kind(launchable)

    assert plan.front_matter(_decomposed(launchable, "hot", kind="hotfix")).get("kind") == "hotfix"
    assert "kind" not in plan.front_matter(_decomposed(launchable, "plain"))

    assert _planned_base(sandbox, "hot") == "origin/main"
    assert _planned_base(sandbox, "plain") == "origin/develop"

    # The chair's resolver feeds its launch `--base`, its carry onto the base and its land; it must agree with `route launch epic`.
    would = _chair_would(sandbox)
    assert "launch_epic:hot@main" in would and "launch_epic:plain" in would, would

    hot = _landing_record(launchable, "hot")
    assert (hot["branch"], hot["parent"]) == ("fix/hot", "main"), hot
    plain = _landing_record(launchable, "plain")
    assert (plain["branch"], plain["parent"]) == ("feat/plain", "develop"), plain
