"""`cox route remove` and `route decline` finish an initiative's unclaimed phase-queue rows, run through the installed `cox`.

The unit tests drive `draft_apply` with fake callables. Here the real land_queue rows in a real store must show it: a
live claim refuses the removal with nothing written, and once the claim is released the queued row reads `removed`.
"""

from smoke import plan

INITIATIVE = {"title": "Ship", "repo": "~/src/app", "draft": "false"}
TASK = {"id": "t1", "title": "First task", "phase": "p1", "state": "ready", "repo": "app"}
INITIATIVE_FILE = "work/ship/initiative.md"
TICKET = "work/ship/p1/t1.md"

SEED = """
import json
from harness import landing_store as ls
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

conn = connect({url!r})
migrate(conn, "2026-12-01T00:00:00Z", default_modules())
for phase in ("p1", "p2"):
    ls.enqueue(conn, ls.PHASE_MERGE, "ship", phase=phase, repo="r", now="2026-12-01T00:00:00Z")
ls.claim(conn, "phase_merge:ship:p2", "host-a", now="2026-12-01T00:00:00Z", lease_until="2099-01-01T00:00:00Z")
conn.close()
print(json.dumps(True))
"""

READ = """
import json
from harness import landing_store as ls
from harness.store_dialect import connect

conn = connect({url!r})
{action}
print(json.dumps({{i["id"]: [i["state"], i["last_error"]] for i in ls.list_items(conn)}}))
conn.close()
"""


def _ok(done):
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def _queue(sandbox, action="pass"):
    return sandbox.python_json(READ.format(url=sandbox.store_url, action=action))


def _imported_initiative(sandbox, initiative=INITIATIVE, task=TASK):
    sandbox.write(INITIATIVE_FILE, plan.work_item_text(initiative, "An initiative."))
    sandbox.write(TICKET, plan.work_item_text(task, "Task body."))
    _ok(sandbox.cox("route", "import"))
    sandbox.python_json(SEED.format(url=sandbox.store_url))


def test_route_remove_waits_for_a_live_phase_claim_then_finishes_the_queued_row(sandbox):
    _imported_initiative(sandbox)
    files = {p: p.read_text(encoding="utf-8") for p in (sandbox.workspace / "work/ship").rglob("*.md")}
    rows = sandbox.store_rows()

    refused = sandbox.cox("route", "remove", "ship", "--reason", "obsolete", "--by", "smoke")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "host-a" in refused.stdout, refused.stdout
    assert sandbox.store_rows() == rows
    assert {p: p.read_text(encoding="utf-8") for p in files} == files
    assert {k: v[0] for k, v in _queue(sandbox).items()} == {"phase_merge:ship:p1": "queued", "phase_merge:ship:p2": "claimed"}

    _queue(sandbox, 'ls.release(conn, "phase_merge:ship:p2", "host-a", now="2026-12-01T00:01:00Z")')
    removed = _ok(sandbox.cox("route", "remove", "ship", "--reason", "obsolete", "--by", "smoke"))
    assert "finished 2 phase-queue row(s) as removed" in removed, removed
    assert sandbox.store_row("ship", "t1")["state"] == "dropped"
    queue = _queue(sandbox)
    assert queue["phase_merge:ship:p1"] == ["removed", "removed by smoke: obsolete"], queue
    assert queue["phase_merge:ship:p2"][0] == "removed", queue


def test_route_decline_of_a_draft_initiative_finishes_its_queued_rows(sandbox):
    _imported_initiative(sandbox, {**INITIATIVE, "draft": "true"}, {**TASK, "state": "todo"})
    _queue(sandbox, 'ls.release(conn, "phase_merge:ship:p2", "host-a", now="2026-12-01T00:01:00Z")')
    out = _ok(sandbox.cox("route", "decline", "ship", "--reason", "not now", "--by", "smoke"))
    assert "finished 2 phase-queue row(s) as removed" in out, out
    assert {v[0] for v in _queue(sandbox).values()} == {"removed"}
