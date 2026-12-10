"""With `landing_areas.phase_prs: stacked`, `cox route launch epic` gives each phase its own draft PR, in dependency
order: p1 against main, then p2 against the p1 branch. The forge is a recording `gh` shim first on PATH."""

from __future__ import annotations

import os
import stat
import sys
import time

import pytest

from smoke import plan

pytest.importorskip("psycopg")

INITIATIVE, NOTE, SECOND = "ship", plan.SMOKE_NOTE, "second.txt"
EXIT_WAIT_S = 120

# A plain recorder: each call appends its arguments as one JSON line, and `plan.gh_creates` alone reads the log back.
# `pr view` finds a head this shim has created, which a restart's lookup needs.
SHIM = f"""#!{sys.executable}
import json, os, sys
log, args = os.environ["GH_SHIM_LOG"], sys.argv[1:]
text = open(log).read() if os.path.exists(log) else ""
with open(log, "a") as out:
    out.write(json.dumps(args) + "\\n")
if args[:2] == ["pr", "create"]:
    print("https://forge.invalid/pr/" + str(text.count('["pr", "create"') + 1))
elif args[:2] == ["pr", "view"] and args[2] == os.environ.get("GH_SHIM_FAIL_VIEW"):
    sys.stderr.write("error connecting to forge.invalid")
    sys.exit(1)
elif args[:2] == ["pr", "view"] and '"--head", ' + json.dumps(args[2]) in text:
    print("https://forge.invalid/pr/existing")
elif args[:2] == ["pr", "view"]:
    sys.stderr.write("no pull requests found for branch")
    sys.exit(1)
"""


def _filed(sandbox) -> None:
    """Initiative `ship`: t1 in phase p1, and t2 in phase p2 that needs t1."""
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship two notes."))
    sandbox.write(f"work/{INITIATIVE}/p1/t1.md", plan.work_item_text(
        {"id": "t1", "title": "Add the note", "state": "ready", "phase": "p1", "repo": "app"}, f"Add {NOTE} holding ok."))
    sandbox.write(f"work/{INITIATIVE}/p2/t2.md", plan.work_item_text(
        {"id": "t2", "title": "Add the second note", "state": "ready", "phase": "p2", "repo": "app", "needs": ["t1"]},
        f"Add {SECOND} holding ok."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr


def _wait_exit(pid: int) -> bool:
    deadline = time.monotonic() + EXIT_WAIT_S
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.2)
    return False


def _run_stacked(launchable, tmp_path, fail_view: str | None = None) -> tuple[str, str]:
    """Run the two-phase epic against the shim; `fail_view` is a head whose `gh pr view` fails with a forge error.
    Returns the shim's log and the tail of the run log."""
    sandbox = launchable.sandbox
    (launchable.cartridges / "smoke" / "cartridge.yaml").write_text(
        plan.team_cartridge_text("smoke", str(launchable.worktrees),
                                 plan.smoke_checks(str(sandbox.home / "lane-env.txt")), phase_prs="stacked"),
        encoding="utf-8")
    bin_dir, log = tmp_path / "ghbin", tmp_path / "gh.log"
    bin_dir.mkdir()
    shim = bin_dir / "gh"
    shim.write_text(SHIM, encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    sandbox.env["GH_SHIM_LOG"] = str(log)
    if fail_view:
        sandbox.env["GH_SHIM_FAIL_VIEW"] = fail_view
    sandbox.env["PATH"] = f"{bin_dir}{os.pathsep}{sandbox.env['PATH']}"

    _filed(sandbox)
    answers = plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE])
    answers["build@t2"] = {"patch": plan.new_file_patch(SECOND, "ok"), "summary": "built", "files_touched": [SECOND],
                           "commands_run": []}
    launchable.scripted(answers)

    launch = sandbox.cox("route", "launch", "epic", "--initiative", f"work/{INITIATIVE}", "--repo", "~/src/app",
                         cwd=sandbox.workspace)
    assert launch.returncode == 0, launch.stdout + launch.stderr
    runs = sandbox.workspace / "runs"
    pid = int((runs / "ship-1.pid").read_text(encoding="utf-8"))
    assert _wait_exit(pid), f"the harness (pid {pid}) was still running after {EXIT_WAIT_S}s"
    run_log = (runs / "ship-1.log").read_text(encoding="utf-8")
    return log.read_text(encoding="utf-8") if log.exists() else "", run_log[-3000:]


def test_stacked_phase_prs_open_as_drafts_in_dependency_order(launchable, repo, tmp_path):
    gh_log, run_log = _run_stacked(launchable, tmp_path)
    assert plan.gh_creates(gh_log) == [
        {"base": "main", "head": f"epic/{INITIATIVE}/p1", "draft": True},
        {"base": f"epic/{INITIATIVE}/p1", "head": f"epic/{INITIATIVE}/p2", "draft": True},
    ], run_log


def test_a_child_phase_is_not_built_while_its_parent_has_no_pr(launchable, repo, tmp_path):
    """`gh pr view` of the p1 head fails with a forge error, not 'no pull requests': p1 is built but gets no PR, so it
    is recorded awaiting_land and p2 is never launched. The hold rule itself is tested on literal sets."""
    gh_log, run_log = _run_stacked(launchable, tmp_path, fail_view=f"epic/{INITIATIVE}/p1")
    assert plan.gh_creates(gh_log) == [], run_log
    assert f"epic/{INITIATIVE}/p2" not in gh_log, run_log
