"""A build that ends `patch_empty`, run through the real `cox route launch epic`: the task's own `verify` command passes
on the branch as it stands, so the task is settled as dropped with its reason and not quarantined; when the command
fails, the task is quarantined and its reason names the check, not `patch_empty`.

The scripted runner answers the build with an empty patch, which the harness's build node refuses as `patch_empty`
(`runner.scripted.built_in_tree`), the way a model that finds nothing to change is refused. Real git and Postgres.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from runner.scripted import TREE
from smoke import plan

psycopg = pytest.importorskip("psycopg")

INITIATIVE, TASK = "ship", "t1"
EXIT_WAIT_S = 120


def _filed(sandbox, verify: str) -> None:
    """Initiative `ship`, one ready task `t1` in phase p1 carrying one `verify` command, imported into the store."""
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the note."))
    sandbox.write(f"work/{INITIATIVE}/p1/{TASK}.md", plan.work_item_text(
        {"id": TASK, "title": "Add the note", "state": "ready", "phase": "p1", "repo": "app",
         "verify": json.dumps([verify])}, "Add the note if it is missing."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr


def _launched_with_an_empty_build(launchable, verify: str) -> str:
    """Run the epic with a build that changes nothing; returns the harness's log once it has exited."""
    sandbox = launchable.sandbox
    _filed(sandbox, verify)
    launchable.scripted({**plan.scripted_epic_responses("", []), TREE: True})  # TREE: the build is applied, and refused if empty
    launch = sandbox.cox("route", "launch", "epic", "--initiative", f"work/{INITIATIVE}", "--repo", "~/src/app",
                         cwd=sandbox.workspace)
    assert launch.returncode == 0, launch.stdout + launch.stderr
    runs = sandbox.workspace / "runs"
    pid = int((runs / "ship-1.pid").read_text(encoding="utf-8"))
    deadline = time.monotonic() + EXIT_WAIT_S
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.2)
    else:
        raise AssertionError(f"the harness (pid {pid}) was still running after {EXIT_WAIT_S}s")
    return (runs / "ship-1.log").read_text(encoding="utf-8")


def _task_row(sandbox) -> tuple:
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        return conn.execute(
            "SELECT state, extra_json->>'settled_reason', extra_json->'quarantine_mark' FROM work_items "
            "WHERE initiative = %s AND task_id = %s", (INITIATIVE, TASK)).fetchone()


def test_an_empty_build_whose_verify_passes_is_settled_as_dropped_and_not_quarantined(launchable, repo):
    log = _launched_with_an_empty_build(launchable, "true")

    state, settled, mark = _task_row(launchable.sandbox)
    assert state == "dropped", log[-3000:]
    assert settled and "verify-1" in settled, settled
    assert mark is None, mark
    assert "0 task(s) quarantined" in log, log[-3000:]


def test_an_empty_build_whose_verify_fails_is_quarantined_naming_the_check_not_patch_empty(launchable, repo):
    log = _launched_with_an_empty_build(launchable, "echo marker-xyz; false")

    state, settled, _ = _task_row(launchable.sandbox)
    assert (state, settled) == ("quarantined", None), log[-3000:]
    said = log[log.index("quarantined task: t1"):]  # the reason runs over several lines; take the rest of the log
    assert said.startswith("quarantined task: t1 — empty build: t1:"), said
    assert "verify-1: echo marker-xyz; false" in said and "marker-xyz\n" in said, said
    assert "patch_empty" not in said, said
