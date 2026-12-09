"""A store-mode decompose keeps the intake's `epic` and `target_branch`, and an intake without them writes rows as before.

`cox route launch decompose` runs the real command with the scripted runner standing in for the model only. The initiative
row it writes must carry both keys in `extra` when the intake names them, and `cox route launch epic --dry-run` on that
initiative must base on `origin/release/x`. An intake that names neither leaves both keys out of `extra`.
"""

from __future__ import annotations

import pytest

from smoke import plan
from smoke.test_chair_launch_queue import _decompose_ready

psycopg = pytest.importorskip("psycopg")

TARGET = "release/x"
EPIC = "epic-a"


def _initiative_extra(sandbox, initiative: str) -> dict:
    row = next(r for r in sandbox.store_rows() if r["kind"] == "initiative" and r["task_id"] == initiative)
    return row.get("extra") or {}


def _decompose(sandbox, initiative: str, fields: dict[str, str]):
    intake = sandbox.write(f"intake/{initiative}.md", plan.work_item_text({"title": f"Idea {initiative}", "repo": "~/src/app", **fields}, f"Build {initiative}."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    decomposed = sandbox.cox(
        "route", "launch", "decompose", "--idea", str(intake), "--initiative-id", initiative, cwd=sandbox.workspace, timeout=300,
    )
    assert decomposed.returncode == 0, decomposed.stdout + decomposed.stderr
    return decomposed


def test_an_intake_naming_epic_and_target_branch_keeps_both_and_the_launch_bases_on_the_branch(launchable, repo):
    sandbox = launchable.sandbox
    sandbox.git(repo.path, "push", "--quiet", "origin", f"main:refs/heads/{TARGET}")  # the branch the intake names
    _decompose_ready(launchable)

    decomposed = _decompose(sandbox, "k1", {"epic": EPIC, "target_branch": TARGET})

    extra = _initiative_extra(sandbox, "k1")
    assert (extra.get("epic"), extra.get("target_branch")) == (EPIC, TARGET), decomposed.stdout
    launch = sandbox.cox(
        "route", "launch", "epic", "--initiative", "work/k1", "--repo", "~/src/app", "--dry-run", cwd=sandbox.workspace, timeout=300,
    )
    assert launch.returncode == 0, launch.stdout + launch.stderr
    assert f"--base origin/{TARGET}" in launch.stdout, launch.stdout


def test_an_intake_naming_neither_key_writes_an_initiative_row_without_them(launchable):
    _decompose_ready(launchable)

    decomposed = _decompose(launchable.sandbox, "k2", {})

    extra = _initiative_extra(launchable.sandbox, "k2")
    assert "epic" not in extra and "target_branch" not in extra, decomposed.stdout
