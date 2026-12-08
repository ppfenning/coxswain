"""A build that returns `patch_empty` for a ticket naming a `cox` command is held or not by its base, end to end.

`cox route launch epic` starts the real harness; the scripted runner answers the build with an empty patch, applied in
a scratch tree of the phase's base, which fails the node as `patch_empty`.

In a coxswain base, which ships the `agent_tools` CLI, the ticket relies on a command the CLI's table lacks. The task
is quarantined as a missing target: reason `missing target:`, attempt cause `ticket`. It is held, and a second launch
builds nothing and spends no second attempt.

A nested command the table registers (`cox route launch epic`) is present, so the empty build is `no_work`.

In a base without that CLI, or whose table cannot load, there is no command check: a `cox` phrase names coxswain
tooling, not this repository's code, so the task is quarantined as `no_work`, not held as a `stale_base` missing target.
"""

from __future__ import annotations

import os
import time

import pytest

from runner.scripted import TREE
from smoke import plan

psycopg = pytest.importorskip("psycopg")

INITIATIVE, TASK = "ship", "t1"
COMMAND = "cox frobnicate widgets"
NESTED_COMMAND = "cox route launch epic"
# `epic` is nested under `launch` and names the root group `route`, as the real table's nested rows do.
CLI_SOURCE = """from dataclasses import dataclass


@dataclass(frozen=True)
class Row:
    name: str
    group: str
    subcommands: tuple = ()


@dataclass(frozen=True)
class Group:
    name: str


COMMAND_TABLE = [(Group("route"), [Row("launch", "route", (Row("epic", "route"),))])]
"""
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


def _seed(launchable, command: str = COMMAND) -> None:
    """The initiative and its one ready task, which runs `command`, imported, with the empty build scripted."""
    sandbox = launchable.sandbox
    sandbox.write(
        f"work/{INITIATIVE}/initiative.md",
        plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the note."),
    )
    sandbox.write(
        f"work/{INITIATIVE}/p1/{TASK}.md",
        plan.work_item_text(
            {"id": TASK, "title": "Use a coxswain command", "state": "ready", "phase": "p1", "repo": "app"},
            f"Run `{command}` and write its output to notes/{TASK}.txt (new).",
        ),
    )
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    answers = plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE])
    launchable.scripted({**answers, "build": EMPTY_BUILD, TREE: True})


def _add_cox_cli(sandbox, repo) -> None:
    """Commit and push an `agent_tools` CLI whose table registers `NESTED_COMMAND` and not `COMMAND`."""
    tools = repo.path / "src" / "tools" / "agent_tools"
    tools.mkdir(parents=True)
    (tools / "__init__.py").write_text("", encoding="utf-8")
    (tools / "cli.py").write_text(CLI_SOURCE, encoding="utf-8")
    sandbox.git(repo.path, "add", "src")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "add the cox cli")
    sandbox.git(repo.path, "push", "--quiet", "origin", "main")


def test_a_build_whose_ticket_names_a_missing_command_in_a_coxswain_base_holds_the_task_and_spends_no_second_attempt(
    launchable, repo
):
    sandbox = launchable.sandbox
    _add_cox_cli(sandbox, repo)
    _seed(launchable)

    first_log = _launched(sandbox, "ship-1")

    first = _attempts(sandbox)
    assert [(kind, cause) for _, _, kind, cause, _ in first] == [("stale_base", "ticket")], (first, first_log[-3000:])
    assert first[0][4].startswith("missing target:") and COMMAND in first[0][4], first
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "quarantined"

    _launched(sandbox, "ship-2")

    assert _attempts(sandbox) == first
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "quarantined"


def test_a_build_whose_ticket_names_a_nested_command_the_coxswain_base_registers_is_not_held(launchable, repo):
    sandbox = launchable.sandbox
    _add_cox_cli(sandbox, repo)
    _seed(launchable, NESTED_COMMAND)

    log = _launched(sandbox, "ship-1")

    attempts = _attempts(sandbox)
    assert [kind for _, _, kind, _, _ in attempts] == ["no_work"], (attempts, log[-3000:])
    assert not any(str(reason).startswith("missing target:") for *_, reason in attempts), attempts


def test_a_build_whose_ticket_names_a_cox_command_in_a_repo_without_the_cox_cli_is_not_a_ticket_defect(
    launchable, repo
):
    sandbox = launchable.sandbox
    _seed(launchable)

    log = _launched(sandbox, "ship-1")

    attempts = _attempts(sandbox)
    assert [kind for _, _, kind, _, _ in attempts] == ["no_work"], (attempts, log[-3000:])
    assert not any(str(reason).startswith("missing target:") for *_, reason in attempts), attempts
