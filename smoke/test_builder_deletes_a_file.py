"""A scripted build whose patch deletes a tracked file is accepted by the handoff gate and rolled up.

`cox route launch epic` starts the installed harness; only the model answers are scripted. The build answer is a unified
diff that deletes README.md, the one file the `repo` fixture commits, as `git rm README.md` would leave it.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from smoke import plan
from smoke.conftest import TEAM

psycopg = pytest.importorskip("psycopg")

INITIATIVE, TASK, DELETED, DELETED_TEXT = "ship", "t1", "README.md", "app"
EXIT_WAIT_S = 120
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


def _filed(sandbox) -> None:
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Remove the readme."))
    sandbox.write(f"work/{INITIATIVE}/p1/{TASK}.md", plan.work_item_text(
        {"id": TASK, "title": "Delete the readme", "state": "ready", "phase": "p1", "repo": "app"}, f"Delete {DELETED}."))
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


def _launched(sandbox, run_id: str) -> str:
    """`cox route launch epic` from the workspace; waits for the detached harness to exit and returns its log."""
    launch = sandbox.cox("route", "launch", "epic", "--initiative", f"work/{INITIATIVE}", "--repo", "~/src/app",
                         cwd=sandbox.workspace)
    assert launch.returncode == 0, launch.stdout + launch.stderr
    runs = sandbox.workspace / "runs"
    pid = int((runs / f"{run_id}.pid").read_text(encoding="utf-8"))
    assert _wait_exit(pid), f"the harness (pid {pid}) was still running after {EXIT_WAIT_S}s"
    return (runs / f"{run_id}.log").read_text(encoding="utf-8")


def _run_status(sandbox, run_id: str) -> tuple[str, object]:
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        row = conn.execute("SELECT status, ended_at FROM runs WHERE run_id = %s", (run_id,)).fetchone()
    assert row is not None, run_id
    return row[0], row[1]


def test_a_scripted_build_that_deletes_a_tracked_file_is_accepted_and_the_phase_branch_loses_it(launchable, repo):
    sandbox = launchable.sandbox
    patch = _deletion_patch(DELETED, DELETED_TEXT)
    assert patch == ("diff --git a/README.md b/README.md\ndeleted file mode 100644\n--- a/README.md\n+++ /dev/null\n"
                     "@@ -1 +0,0 @@\n-app\n")
    _without_note_check(launchable)
    _filed(sandbox)
    launchable.scripted(plan.scripted_epic_responses(patch, [DELETED]))
    log = _launched(sandbox, "ship-1")
    assert SUMMARY.format(run="ship-1") in log, log[-3000:]

    status, ended_at = _run_status(sandbox, "ship-1")
    assert status == "ok" and ended_at, (status, ended_at)
    row = sandbox.store_row(INITIATIVE, TASK)
    assert (row["state"], row["updated_by"]) == ("approved", "epic-driver:ship-1"), row

    assert DELETED not in sandbox.git(repo.path, "ls-tree", "--name-only", PHASE_BRANCH).splitlines()
    assert DELETED in sandbox.git(repo.path, "ls-tree", "--name-only", f"{PHASE_BRANCH}~1").splitlines()
