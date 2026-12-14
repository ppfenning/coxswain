"""A phase lane on a host whose profile routes a review role (`host_providers`) builds on the phase tip, not on main.

With a routed role the run's runner is a `RoleRunner`. Its routed and default runners kept the `repo_dir` the harness
set once, the team checkout on main, so a task that edits a file only the phase branch holds had its scratch cut from
main and failed `patch_outside_scratch` (E1, 2026-12-14). Here t3 needs t1 and deletes `notes/t1.txt`, which exists
on `epic/ship/p1` and not on main. The real `cox worker` runs the lane; the scripted runner stands in for the model and,
with its `@tree` mark, builds in its `repo_dir`'s tree the way the Claude Code runner does.

One limit: the routed role is `review_phase`, answered by a second scripted profile, so no `claude` runs here.
"""

from __future__ import annotations

import json
import socket

import pytest

from smoke.test_phase_lane import (  # noqa: F401
    APPROVE,
    Worker,
    _answers,
    _commits,
    _row,
    _run_log,
    _steps,
    lane_machine,
)

pytest.importorskip("psycopg")

DELETE_T1 = "diff --git a/notes/t1.txt b/notes/t1.txt\ndeleted file mode 100644\n--- a/notes/t1.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-t1\n"


def test_a_host_providers_lane_builds_a_task_that_edits_a_file_only_the_phase_branch_holds(lane_machine):  # noqa: F811
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    config = sandbox.home / ".config" / "agent-tools"
    standin = sandbox.home / "standin.json"
    standin.write_text(json.dumps({"review_phase": APPROVE}), encoding="utf-8")
    (config / "standin.yaml").write_text(f"runner: scripted\nscripted: {standin}\ntiers: {{}}\n", encoding="utf-8")
    provider = config / "provider.yaml"
    routes = f"host_providers:\n  {socket.gethostname()}:\n    review_phase: standin.yaml\n"
    provider.write_text(provider.read_text(encoding="utf-8") + routes, encoding="utf-8")

    answers = _answers({"t1": 1, "t2": 1, "t3": 1})
    del answers["review_phase"]  # the routed standin answers it; the default runner must not be the one reviewing
    answers["@tree"] = True
    answers["build@t3"] = {"patch": DELETE_T1, "summary": "removed the note", "files_touched": ["notes/t1.txt"],
                           "commands_run": []}
    launchable.scripted(answers)
    Worker(sandbox, env, "once", "--name", name).finished()

    run_id = _row(sandbox)["run_id"]
    log = _run_log(sandbox, run_id)
    assert "patch_outside_scratch" not in log and "scratch_base_mismatch" not in log, log[-3000:]
    built = {s["task_id"]: s for s in _steps(sandbox, run_id) if s["kind"] == "build"}
    assert built["t3"]["ok"] == 1, built
    assert {c["task"] for c in _commits(sandbox, repo.origin)} == {"t1", "t2", "t3"}
    assert "notes/t1.txt" not in sandbox.git(repo.origin, "ls-tree", "-r", "--name-only", "epic/ship/p1").splitlines()
