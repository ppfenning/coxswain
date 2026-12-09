"""An intake that names `target_branch: release/x` keeps it through a decompose against the store, and the launch bases on it.

`cox route launch decompose` runs the real command with the scripted runner standing in for the model only. In store
mode it writes the plan as rows through `route_plan.plan_from_result` and `queue_rows.plan_to_rows`. The initiative row
must carry the intake's `target_branch` and `epic` in `extra`, and `cox route launch epic --dry-run` on that initiative must name
`origin/release/x` as its `--base`, not the repository's default branch. A caller that drops the field fails both.
"""

from __future__ import annotations

import pytest

from smoke import plan
from smoke.test_chair_launch_queue import _decompose_ready

psycopg = pytest.importorskip("psycopg")

TARGET = "release/x"
EPIC = "epic-a"
INITIATIVE = "n1"


def _initiative_row(sandbox) -> dict:
    return next(r for r in sandbox.store_rows() if r["kind"] == "initiative" and r["task_id"] == INITIATIVE)


def test_an_intake_naming_a_target_branch_keeps_it_through_the_store_and_the_launch_bases_on_it(launchable, repo):
    sandbox = launchable.sandbox
    sandbox.git(repo.path, "push", "--quiet", "origin", f"main:refs/heads/{TARGET}")  # the branch the intake names
    _decompose_ready(launchable)
    intake = sandbox.write(
        f"intake/{INITIATIVE}.md",
        plan.work_item_text(
            {"title": "Idea n1", "repo": "~/src/app", "target_branch": TARGET, "epic": EPIC}, "Build n1.",
        ),
    )
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr

    decomposed = sandbox.cox(
        "route", "launch", "decompose", "--idea", str(intake), "--initiative-id", INITIATIVE, cwd=sandbox.workspace, timeout=300,
    )
    assert decomposed.returncode == 0, decomposed.stdout + decomposed.stderr
    extra = _initiative_row(sandbox).get("extra") or {}
    assert extra.get("target_branch") == TARGET, decomposed.stdout
    assert extra.get("epic") == EPIC, decomposed.stdout

    launch = sandbox.cox(
        "route", "launch", "epic", "--initiative", f"work/{INITIATIVE}", "--repo", "~/src/app", "--dry-run",
        cwd=sandbox.workspace, timeout=300,
    )
    assert launch.returncode == 0, launch.stdout + launch.stderr
    assert f"--base origin/{TARGET}" in launch.stdout, launch.stdout
