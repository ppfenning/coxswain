"""A hotfix initiative plans its pull request against `main` from a `fix/` branch; one with no kind keeps `develop` and `feat/`.

The team cartridge routes by kind: `landing_areas.base_by_kind: {hotfix: main}`, and `initiative_pr.branch` maps `develop`
to `feat/{name}` and `main` to `fix/{name}`. The repository's origin HEAD is `develop`. The two initiatives are seeded as
files, standing in for a decomposed hotfix intake: a decompose needs a model run, and the intake-to-frontmatter step has
its own tests (`smoke/test_hotfix_intake_base.py`).

Each goes through the installed `cox route launch epic`. Its dry run prints the harness argv, whose `--base` is the base
the epic cuts from. That argv is the whole of the dry-run plan: it names no pull request target and no branch. Those two
are read from the landing record the real, offline (scripted) run writes, whose parent is the branch the initiative's
pull request targets. A fact the plan does not show fails with a message that says so; no code is edited to show it.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from smoke import plan

psycopg = pytest.importorskip("psycopg")

EXIT_WAIT_S = 180
LANDING = {
    "base_by_kind": {"hotfix": "main"},
    "initiative_pr": {"branch": {"develop": "feat/{name}", "main": "fix/{name}"}},
}
HOTFIX, PLAIN = "hotfix-one", "plain-one"


def _routed_by_kind(launchable) -> None:
    """The team cartridge with the routing by kind added to its landing areas."""
    path = launchable.cartridges / "smoke" / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["landing_areas"] = {**cartridge["landing_areas"], **LANDING}
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")


def _develop_is_the_default(sandbox, repo) -> None:
    """`develop`, cut from main and pushed, is origin's HEAD; `main` stays on origin; the clone has `develop` out, clean."""
    sandbox.git(repo.path, "checkout", "--quiet", "-b", "develop")
    sandbox.git(repo.path, "push", "--quiet", "origin", "develop")
    sandbox.git(repo.origin, "symbolic-ref", "HEAD", "refs/heads/develop")
    sandbox.git(repo.path, "remote", "set-head", "origin", "develop")


def _filed(sandbox, name: str, **fields: str) -> None:
    """Initiative `name` with one ready task in phase p1, written as files and imported as `cox route import` does."""
    sandbox.write(f"work/{name}/initiative.md",
                  plan.work_item_text({"id": name, "title": name.title(), "repo": "~/src/app", **fields}, f"Fix {name}."))
    sandbox.write(f"work/{name}/p1/t1.md", plan.work_item_text(
        {"id": "t1", "title": "Add the note", "state": "ready", "phase": "p1", "repo": "app"}, f"Add {plan.SMOKE_NOTE} holding ok."))
    imported = sandbox.cox("route", "import", cwd=sandbox.workspace)
    assert imported.returncode == 0, imported.stdout + imported.stderr


def _launch(sandbox, name: str, *flags: str):
    return sandbox.cox("route", "launch", "epic", "--initiative", f"work/{name}", "--repo", "~/src/app", *flags,
                       cwd=sandbox.workspace, timeout=300)


def _base_of(dry_run_line: str) -> str | None:
    """The word after `--base` in a `dry-run: <argv>` line; None when the argv has none."""
    argv = dry_run_line.removeprefix("dry-run: ").split()
    return argv[argv.index("--base") + 1] if "--base" in argv else None


def _planned_base(sandbox, name: str) -> str | None:
    """The `--base` of the harness argv the installed dry-run launch prints for `name`."""
    done = _launch(sandbox, name, "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr
    line = next((l for l in done.stdout.splitlines() if l.startswith("dry-run: ")), "")
    return _base_of(line)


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
    """Run the epic for real and offline, wait for it to exit, and return its landing record from the lander's store."""
    sandbox = launchable.sandbox
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE]))
    done = _launch(sandbox, name)
    assert done.returncode == 0, done.stdout + done.stderr
    run_id = next((line.removeprefix("run ") for line in done.stdout.splitlines() if line.startswith("run ")), None)
    assert run_id, done.stdout
    runs = sandbox.workspace / "runs"
    pid = int((runs / f"{run_id}.pid").read_text(encoding="utf-8"))
    assert _wait_exit(pid), f"the harness (pid {pid}) was still running after {EXIT_WAIT_S}s"
    record = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import landing_store as ls; "
        f"print(json.dumps(ls.get_record(lander_ports.connect(Path({str(runs)!r})), {name!r})))")
    log = (runs / f"{run_id}.log").read_text(encoding="utf-8")
    assert isinstance(record, dict), f"the plan does not show a landing record for {name}; the run's log:\n{log[-3000:]}"
    return record


def test_base_of_reads_the_word_after_base_and_none_when_absent() -> None:
    assert _base_of("dry-run: python shell.py epic --base origin/main --repo r") == "origin/main"
    assert _base_of("dry-run: python shell.py epic --repo r") is None


def test_a_hotfix_initiative_plans_a_pr_against_main_on_the_fix_branch(launchable, repo):
    sandbox = launchable.sandbox
    _develop_is_the_default(sandbox, repo)
    _routed_by_kind(launchable)
    _filed(sandbox, HOTFIX, kind="hotfix")
    assert plan.front_matter((sandbox.workspace / "work" / HOTFIX / "initiative.md").read_text(encoding="utf-8")).get("kind") == "hotfix"

    base = _planned_base(sandbox, HOTFIX)
    assert base == "origin/main", f"the dry-run plan does not show base origin/main for the hotfix initiative: base is {base!r}"
    record = _landing_record(launchable, HOTFIX)
    assert (record["branch"], record["parent"]) == (f"fix/{HOTFIX}", "main"), (
        f"the plan does not show a PR target of main on branch fix/{HOTFIX} for the hotfix initiative: {record}")


def test_an_initiative_with_no_kind_keeps_the_develop_base_and_feat_branch(launchable, repo):
    sandbox = launchable.sandbox
    _develop_is_the_default(sandbox, repo)
    _routed_by_kind(launchable)
    _filed(sandbox, PLAIN)
    assert "kind" not in plan.front_matter((sandbox.workspace / "work" / PLAIN / "initiative.md").read_text(encoding="utf-8"))

    base = _planned_base(sandbox, PLAIN)
    assert base == "origin/develop", f"the dry-run plan does not keep base origin/develop for the initiative with no kind: base is {base!r}"
    record = _landing_record(launchable, PLAIN)
    assert (record["branch"], record["parent"]) == (f"feat/{PLAIN}", "develop"), (
        f"the plan does not show a PR target of develop on branch feat/{PLAIN} for the initiative with no kind: {record}")
