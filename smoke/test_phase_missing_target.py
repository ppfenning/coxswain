"""A build that returns `patch_empty` for a ticket naming a command its base lacks is the ticket's fault, end to end.

`cox route launch epic` starts the real harness; the scripted runner answers the build with an empty patch, applied in
a scratch tree of the phase's base, which fails the node as `patch_empty`. The ticket relies on a `cox` command no
tracked code of the base holds, so the task is quarantined as a missing target: reason `missing target:`, attempt
cause `ticket`. The task is held, and a second launch builds nothing and spends no second attempt.
"""

from __future__ import annotations

import os
import time

import pytest

from runner.scripted import TREE
from smoke import plan

psycopg = pytest.importorskip("psycopg")

INITIATIVE, TASK = "ship", "t1"
MISSING = "cox frobnicate widgets"
EMPTY_BUILD = {"patch": "", "summary": "nothing to change", "files_touched": [], "commands_run": []}
EXIT_WAIT_S = 120


def _launched(sandbox, run_id: str) -> str:
    """`cox route launch epic` from the workspace; waits for the detached harness to exit and returns its log."""
    launch = sandbox.cox(
        "route", "launch", "epic", "--initiative", f"work/{INITIATIVE}", "--repo", "~/src/app", cwd=sandbox.workspace
    )
    assert launch.returncode == 0, launch.stdout + launch.stderr
    runs = sandbox.workspace / "runs"
    pid = int((runs / f"{run_id}.pid").read_text(encoding="utf-8"))
    deadline = time.monotonic() + EXIT_WAIT_S
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.2)
    else:
        raise AssertionError(f"the harness (pid {pid}) was still running after {EXIT_WAIT_S}s")
    return (runs / f"{run_id}.log").read_text(encoding="utf-8")


def _attempts(sandbox) -> list[tuple]:
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        return conn.execute(
            "SELECT run_id, seq, kind, cause, reason FROM attempts WHERE task_id = %s ORDER BY run_id, seq", (TASK,)
        ).fetchall()


def test_a_build_whose_ticket_names_a_missing_command_holds_the_task_with_cause_ticket_and_spends_no_second_attempt(
    launchable, repo
):
    sandbox = launchable.sandbox
    sandbox.write(
        f"work/{INITIATIVE}/initiative.md",
        plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the note."),
    )
    sandbox.write(
        f"work/{INITIATIVE}/p1/{TASK}.md",
        plan.work_item_text(
            {"id": TASK, "title": "Use a missing command", "state": "ready", "phase": "p1", "repo": "app"},
            f"Run `{MISSING}` and write its output to notes/{TASK}.txt.",
        ),
    )
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    answers = plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE])
    launchable.scripted({**answers, "build": EMPTY_BUILD, TREE: True})

    first_log = _launched(sandbox, "ship-1")

    first = _attempts(sandbox)
    assert [(kind, cause) for _, _, kind, cause, _ in first] == [("stale_base", "ticket")], (first, first_log[-3000:])
    assert first[0][4].startswith("missing target:") and MISSING in first[0][4], first
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "quarantined"

    _launched(sandbox, "ship-2")

    assert _attempts(sandbox) == first
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "quarantined"
