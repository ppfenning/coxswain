"""`cox chair status` shows a ready task held past a pass by another initiative's unfinished task, against a real Postgres.

Initiative `beta` has a ready task `b-1` that needs `a-1` of initiative `alpha`, which is still building. The row of
`b-1` is backdated past one chair pass. The real `cox chair status` reads the work items through the store and names the
held task and its blocker under `waiting:`. When `a-1` is done the section is gone. Nothing is stubbed.
"""

from __future__ import annotations

import pytest

from smoke import plan

psycopg = pytest.importorskip("psycopg")

LONG_AGO = "2020-01-01T00:00:00+00:00"  # far past one pass, which is five minutes


def _seed(sandbox) -> None:
    for initiative in ("alpha", "beta"):
        sandbox.write(f"work/{initiative}/initiative.md", plan.work_item_text({"id": initiative, "title": initiative}, "An initiative."))
    sandbox.write("work/alpha/p1/a-1.md", plan.work_item_text(
        {"id": "a-1", "title": "Build", "phase": "p1", "state": "in_progress"}, "Body."))
    sandbox.write("work/beta/p1/b-1.md", plan.work_item_text(
        {"id": "b-1", "title": "Wait", "phase": "p1", "state": "ready", "needs": "[a-1]"}, "Body."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr


def _set(sandbox, sql: str, *params: str) -> None:
    with psycopg.connect(sandbox.store_url, connect_timeout=10, autocommit=True) as conn:
        conn.execute(sql, params)


def test_a_task_held_past_a_pass_by_another_initiative_shows_under_waiting_and_clears_when_it_is_done(sandbox):
    _seed(sandbox)
    _set(sandbox, "UPDATE work_items SET updated_at = %s WHERE task_id = 'b-1'", LONG_AGO)
    held = sandbox.cox("chair", "status", timeout=120)
    assert "waiting:" in held.stdout and "  b-1 waits on a-1" in held.stdout, held.stdout + held.stderr
    _set(sandbox, "UPDATE work_items SET state = 'done' WHERE task_id = 'a-1'")
    clear = sandbox.cox("chair", "status", timeout=120)
    assert "waiting:" not in clear.stdout, clear.stdout + clear.stderr
