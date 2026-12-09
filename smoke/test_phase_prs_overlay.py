"""A project overlay's `landing_areas.phase_prs` is validated where `cox route launch` resolves the repo's cartridge.

The unit tests call `overlay_errors` on a literal mapping. Here the installed `cox` reads `.agent/cartridge.yaml` from
a committed repository and refuses the launch, so the check is reached the way a person reaches it.
"""

from __future__ import annotations

import pytest

from smoke import plan

pytest.importorskip("psycopg")

INITIATIVE = "ship"
REFUSAL = "project layer overlay refuses landing_areas.phase_prs: must be one of 'merge', 'stacked', got 'sideways'"


def test_a_repo_overlay_with_an_unknown_phase_prs_refuses_the_launch(launchable, repo):
    sandbox = launchable.sandbox
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the note."))
    sandbox.write(f"work/{INITIATIVE}/p1/t1.md", plan.work_item_text(
        {"id": "t1", "title": "Add the note", "state": "ready", "phase": "p1", "repo": "app"}, f"Add {plan.SMOKE_NOTE}."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    (repo.path / ".agent").mkdir()
    (repo.path / ".agent" / "cartridge.yaml").write_text("landing_areas:\n  phase_prs: sideways\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent/cartridge.yaml")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "overlay")

    launch = sandbox.cox("route", "launch", "epic", "--initiative", f"work/{INITIATIVE}", "--repo", "~/src/app",
                         cwd=sandbox.workspace)

    assert launch.returncode == 2, launch.stdout + launch.stderr
    assert REFUSAL in launch.stdout, launch.stdout
