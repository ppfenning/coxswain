"""The pre-build needs check, end to end: `cox route launch epic` starts the real harness, and the driver refuses a task
whose ticket says an earlier phase added a function the phase base does not hold. The task is quarantined with cause
`ticket` before any build, so it has no step and no attempt. A task naming a file the base does hold is built as usual.

The machine is `test_harness_launch.py`'s: the scripted runner stands in for the model, the rest is real. The scripted
build would succeed, so a task refused here shows the refusal, not a failed build.
"""

from __future__ import annotations

import pytest

from smoke import plan
from smoke.test_harness_launch import INITIATIVE, NOTE, TASK, _launched, _responses, _steps

psycopg = pytest.importorskip("psycopg")

PHASE = "p2-later"
MISSING = 'p1 added a "removed" state and a finish-as-removed function to `lib.py`. Add the note holding ok.'
PRESENT = "An earlier phase added `README.md`. Add the note holding ok."


def _filed(sandbox, body: str) -> None:
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the note."))
    sandbox.write(f"work/{INITIATIVE}/{PHASE}/{TASK}.md", plan.work_item_text(
        {"id": TASK, "title": "Add the note", "state": "ready", "phase": PHASE, "repo": "app"}, body))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr


def _scalar(sandbox, sql: str, *args: str) -> object:
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        row = conn.execute(sql, args).fetchone()
    return None if row is None else row[0]


def test_a_task_naming_a_function_the_phase_base_lacks_is_refused_before_any_build(launchable, repo):
    sandbox = launchable.sandbox
    # The base holds lib.py, but it has neither the state nor the function the ticket says p1 added.
    (repo.path / "lib.py").write_text("def other():\n    return 1\n", encoding="utf-8")
    sandbox.git(repo.path, "add", "lib.py")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "lib")
    sandbox.git(repo.path, "push", "--quiet", "origin", "main")
    _filed(sandbox, MISSING)
    _responses(launchable)
    log = _launched(sandbox, "ship-1")

    refusal = next((line for line in log.splitlines() if f"needs: {TASK} refused (missing dependency:" in line), "")
    assert "`removed` is named as already on the phase base" in refusal, log[-3000:]
    assert "`finish_as_removed` or `finish_removed`" in refusal, log[-3000:]
    assert "not defined in `lib.py`" in refusal, log[-3000:]
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "quarantined"
    cause = _scalar(sandbox, "SELECT record_json->>'cause' FROM task_records WHERE run_id = %s AND task_id = %s",
                    "ship-1", TASK)
    assert cause == "ticket", cause
    # Refused before any build: no step and no attempt for the task.
    assert [s for s in _steps(sandbox, "ship-1") if s["task_id"] == TASK] == []
    assert _scalar(sandbox, "SELECT count(*) FROM attempts WHERE run_id = %s AND task_id = %s", "ship-1", TASK) == 0


def test_a_task_whose_names_live_in_another_file_is_refused_naming_that_file(launchable, repo):
    sandbox = launchable.sandbox
    # The names exist on the base, but in store.py, not in the lib.py the ticket names.
    (repo.path / "lib.py").write_text("def other():\n    return 1\n", encoding="utf-8")
    (repo.path / "store.py").write_text('STATES = ("removed",)\n\n\ndef finish_removed():\n    return 1\n', encoding="utf-8")
    sandbox.git(repo.path, "add", "lib.py", "store.py")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "lib and store")
    sandbox.git(repo.path, "push", "--quiet", "origin", "main")
    _filed(sandbox, MISSING)
    _responses(launchable)
    log = _launched(sandbox, "ship-1")

    refusal = next((line for line in log.splitlines() if f"needs: {TASK} refused (missing dependency:" in line), "")
    assert "not defined in `lib.py`; it is defined in `store.py`" in refusal, log[-3000:]
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "quarantined"
    cause = _scalar(sandbox, "SELECT record_json->>'cause' FROM task_records WHERE run_id = %s AND task_id = %s",
                    "ship-1", TASK)
    assert cause == "ticket", cause
    assert [s for s in _steps(sandbox, "ship-1") if s["task_id"] == TASK] == []
    assert _scalar(sandbox, "SELECT count(*) FROM attempts WHERE run_id = %s AND task_id = %s", "ship-1", TASK) == 0


def test_a_task_naming_a_function_that_lives_in_a_non_python_file_is_built(launchable, repo):
    sandbox = launchable.sandbox
    # The base holds the Rust function the ticket names, in the file it names, in prose the check must not misread.
    (repo.path / "ui.rs").write_text("pub fn render_frame() -> u8 {\n    1\n}\n", encoding="utf-8")
    sandbox.git(repo.path, "add", "ui.rs")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "ui")
    sandbox.git(repo.path, "push", "--quiet", "origin", "main")
    _filed(sandbox, "The earlier phase added `render_frame` to `ui.rs`. Branch from `main`. Add the note holding ok.")
    _responses(launchable)
    log = _launched(sandbox, "ship-1")

    assert "refused (missing dependency" not in log, log[-3000:]
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "approved"


def test_a_task_naming_a_file_the_phase_base_holds_is_built(launchable, repo):
    sandbox = launchable.sandbox
    _filed(sandbox, PRESENT)
    _responses(launchable)
    log = _launched(sandbox, "ship-1")

    assert "refused (missing dependency" not in log, log[-3000:]
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/{PHASE}:{NOTE}") == "ok"
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "approved"
