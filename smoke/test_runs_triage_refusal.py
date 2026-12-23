"""`cox runs triage` reports a land refusal older than the chair's actions window, over a real Postgres store.

The store holds a quarantined task `t1` of initiative `ship`, a refusal of `ship`'s phase `p1` thirty days old, a newer
refusal of another initiative's phase of the same name, and thousands of old `needs_chair` rows no kept cause holds.
The installed `cox runs triage t1 --json` reads the refusal by kind and initiative, at any age, and no other
initiative's refusal and none of the `needs_chair` rows reach it. Nothing is stubbed.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from smoke import plan

psycopg = pytest.importorskip("psycopg")

OLD_REASON = "refused long ago"
OTHER_REASON = "other initiative"

QUARANTINE = """import json
from harness import store_api
url = {url!r}
row = next(r for r in store_api.queue_rows(url, "ship") if r["task_id"] == "t1")
print(json.dumps(type(store_api.upsert_queue_row(url, {{**row, "state": "quarantined"}}, "2026-11-20T10:00:00Z")).__name__))
"""

ACTIONS = """import json, psycopg
with psycopg.connect({url!r}) as conn:
    for ts, initiative, reason in {refusals!r}:
        doc = {{"kind": "land_phase", "initiative": initiative, "phase": "p1", "run": "r1", "status": "refused",
               "head": "h1", "reason": reason}}
        conn.execute(
            "INSERT INTO chair_actions (ts, epoch, holder, kind, target, status, reason, action_json) "
            "VALUES (%s, 1, 'chair', 'land_phase', %s, 'refused', %s, %s::jsonb)",
            (ts, initiative, reason, json.dumps(doc)),
        )
    conn.execute(
        "INSERT INTO chair_actions (ts, epoch, holder, kind, target, status, reason, action_json) "
        "SELECT %s, 1, 'chair', 'needs_chair', 'i' || n, 'recorded', 'held', "
        "jsonb_build_object('kind', 'needs_chair', 'cause', 'held t' || n, 'initiative', 'i' || n) "
        "FROM generate_series(1, 5000) AS n",
        ({old!r},),
    )
    print(json.dumps(conn.execute("SELECT count(*) FROM chair_actions").fetchone()[0]))
"""


def _iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _seed(sandbox) -> None:
    """Task t1 of `ship` quarantined, and the chair_actions rows the triage reads past."""
    sandbox.write("work/ship/initiative.md", plan.work_item_text({"id": "ship", "title": "Ship"}, "Ship it."))
    fields = {"state": "ready", "title": "Task t1", "id": "t1", "phase": "p1", "repo": "app"}
    sandbox.write("work/ship/p1/t1.md", plan.work_item_text(fields, "Task t1 body"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    assert sandbox.python_json(QUARANTINE.format(url=sandbox.store_url)) == "Upserted"
    now = datetime.now(UTC)
    refusals = [
        (_iso(now - timedelta(days=30)), "ship", OLD_REASON),
        (_iso(now - timedelta(hours=1)), "other", OTHER_REASON),
    ]
    code = ACTIONS.format(url=sandbox.store_url, refusals=refusals, old=_iso(now - timedelta(days=20)))
    assert sandbox.python_json(code) == 5002


def test_runs_triage_reports_a_land_refusal_older_than_the_actions_window(sandbox):
    _seed(sandbox)
    done = sandbox.cox("runs", "triage", "t1", "--json")
    assert done.returncode == 0, done.stdout + done.stderr
    doc = json.loads(done.stdout)
    assert (doc["task_id"], doc["initiative"], doc["state"]) == ("t1", "ship", "quarantined"), doc
    assert doc["land_refusal"]["reason"] == OLD_REASON, doc
