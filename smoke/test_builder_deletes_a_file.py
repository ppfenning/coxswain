"""A scripted build whose patch deletes a tracked file is accepted by the handoff gate and rolled up.

`cox route launch epic` starts the installed harness; only the model answers are scripted. The build answer is a unified
diff that deletes README.md, the one file the `repo` fixture commits, as `git rm README.md` would leave it.

Three limits. The cartridge copy drops its `note` check, which cannot pass on a delete-only patch, so this does not run
the shipped cartridge's landing checks. The model's answer is scripted, so the builder's allowlist and `git rm` do not
run here. The patch is hand-written; that a real `git rm` becomes an accepted patch is proven by
`test_build_output_valid_accepts_the_runner_captured_patch_of_a_git_rm` in src/graphs/tests/test_lifecycle_propose.py.
"""

from __future__ import annotations

import json

import pytest

from smoke import plan
from smoke.conftest import TEAM

pytest.importorskip("psycopg")

INITIATIVE, TASK, DELETED, DELETED_TEXT = "ship", "t1", "README.md", "app"
SUMMARY = "epic {run}: 1 phase(s) complete, 0 partial, 0 blocked, 0 awaiting land, 0 task(s) quarantined"
PHASE_BRANCH = f"epic/{INITIATIVE}/p1"


def _deletion_patch(path: str, text: str) -> str:
    """A unified diff that deletes `path`, which holds the one line `text`."""
    return f"diff --git a/{path} b/{path}\ndeleted file mode 100644\n--- a/{path}\n+++ /dev/null\n@@ -1 +0,0 @@\n-{text}\n"


def _without_note_check(launchable) -> None:
    """The cartridge's `note` check greps for a file a build adds, so it cannot pass on a patch that only deletes."""
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["landing_areas"]["checks"] = [c for c in cartridge["landing_areas"]["checks"] if c["name"] != "note"]
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")


def test_a_scripted_build_that_deletes_a_tracked_file_is_accepted_under_a_cartridge_without_its_note_check(launchable, repo):
    sandbox = launchable.sandbox
    _without_note_check(launchable)
    sandbox.file_initiative(INITIATIVE, TASK, "Remove the readme.", "Delete the readme", f"Delete {DELETED}.")
    launchable.scripted(plan.scripted_epic_responses(_deletion_patch(DELETED, DELETED_TEXT), [DELETED]))
    _, log = sandbox.launch_epic(INITIATIVE, "ship-1")
    assert SUMMARY.format(run="ship-1") in log, log[-3000:]

    run = sandbox.run_row("ship-1")
    assert run is not None and run["status"] == "ok" and run["ended_at"], run
    row = sandbox.store_row(INITIATIVE, TASK)
    assert (row["state"], row["updated_by"]) == ("approved", "epic-driver:ship-1"), row

    assert DELETED not in sandbox.git(repo.path, "ls-tree", "--name-only", PHASE_BRANCH).splitlines()
    assert DELETED in sandbox.git(repo.path, "ls-tree", "--name-only", f"{PHASE_BRANCH}~1").splitlines()
