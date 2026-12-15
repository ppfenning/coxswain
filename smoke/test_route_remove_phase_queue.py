"""`cox route remove` and `route decline` finish an initiative's unclaimed `phase_queue` rows, run through the installed `cox`.

The unit tests cover only the pure functions. Here real `phase_queue` rows in a real store must show the edge: a
live worker claim refuses the removal with nothing written, and once the claim is gone the ready row reads
`finished` with outcome `removed`, and no worker can claim it. A second remove finishes a row the first left ready.
"""

from smoke import plan

INITIATIVE = {"title": "Ship", "repo": "~/src/app", "draft": "false"}
TASK = {"id": "t1", "title": "First task", "phase": "p1", "state": "ready", "repo": "app"}
INITIATIVE_FILE = "work/ship/initiative.md"
TICKET = "work/ship/p1/t1.md"

SEED = """
import json
from harness import store_phases as sp
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

conn = connect({url!r})
migrate(conn, "2026-12-01T00:00:00Z", default_modules())
changes = [{{"op": "insert", "initiative": "ship", "phase": ph, "kind": "build", "repo": "r", "requires": [],
            "band": 1, "seq": n}} for n, ph in enumerate(("p1", "p2"))]
sp.apply_changes(conn, changes, "chair")
claim = sp.claim_next(conn, "host-a", [], 1)
conn.close()
print(json.dumps(claim.phase))
"""

READ = """
import json
from harness import store_phases as sp
from harness.store_dialect import connect

conn = connect({url!r})
{action}
print(json.dumps({{r["phase"]: [r["state"], r["outcome"], r["reason"], r["claimed_by"]] for r in sp.list_rows(conn)}}))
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
    return sandbox.python_json(SEED.format(url=sandbox.store_url))


def test_route_remove_waits_for_a_live_phase_claim_then_finishes_the_ready_row(sandbox):
    held = _imported_initiative(sandbox)
    free = "p2" if held == "p1" else "p1"
    files = {p: p.read_text(encoding="utf-8") for p in (sandbox.workspace / "work/ship").rglob("*.md")}
    rows = sandbox.store_rows()

    refused = sandbox.cox("route", "remove", "ship", "--reason", "obsolete", "--by", "smoke")
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "host-a" in refused.stdout, refused.stdout
    assert sandbox.store_rows() == rows
    assert {p: p.read_text(encoding="utf-8") for p in files} == files
    assert {k: v[0] for k, v in _queue(sandbox).items()} == {held: "claimed", free: "ready"}

    _queue(sandbox, f"sp.finish(conn, sp.Claim('ship', {held!r}, 1, '', {{}}), 'host-a', 'failed', 'gone')")
    removed = _ok(sandbox.cox("route", "remove", "ship", "--reason", "obsolete", "--by", "smoke"))
    assert "phase-queue row(s) as removed" in removed, removed
    assert sandbox.store_row("ship", "t1")["state"] == "dropped"
    queue = _queue(sandbox)
    assert queue[free][:3] == ["finished", "removed", "obsolete"], queue
    after = _queue(sandbox, "sp.claim_next(conn, 'host-b', [], 1)")
    assert "host-b" not in {v[3] for v in after.values()}, after  # no worker can claim the removed row


def test_route_decline_of_a_draft_initiative_finishes_its_ready_rows(sandbox):
    held = _imported_initiative(sandbox, {**INITIATIVE, "draft": "true"}, {**TASK, "state": "todo"})
    _queue(sandbox, f"sp.finish(conn, sp.Claim('ship', {held!r}, 1, '', {{}}), 'host-a', 'failed', 'gone')")
    out = _ok(sandbox.cox("route", "decline", "ship", "--reason", "not now", "--by", "smoke"))
    assert "phase-queue row(s) as removed" in out, out
    assert {v[0] for v in _queue(sandbox).values()} == {"finished"}


def test_a_second_route_remove_finishes_the_row_a_first_remove_left_ready(sandbox):
    held = _imported_initiative(sandbox)
    free = "p2" if held == "p1" else "p1"
    _queue(sandbox, f"sp.finish(conn, sp.Claim('ship', {held!r}, 1, '', {{}}), 'host-a', 'failed', 'gone')")
    _ok(sandbox.cox("route", "remove", "ship", "--reason", "obsolete", "--by", "smoke"))
    assert _queue(sandbox)[free][:3] == ["finished", "removed", "obsolete"]
    # the finish a stopped first remove never ran: put the row back to ready, as the 2026-12-02 evidence found it
    _queue(sandbox, f"sp.apply_changes(conn, [{{'op': 'reopen', 'initiative': 'ship', 'phase': {free!r}, 'requires': [], 'epoch': 0}}], 'smoke')")
    assert _queue(sandbox)[free][0] == "ready"

    again = _ok(sandbox.cox("route", "remove", "ship", "--reason", "obsolete", "--by", "smoke"))
    assert "already declined" in again and "finished 1 phase-queue row(s) as removed" in again, again
    assert _queue(sandbox)[free][:3] == ["finished", "removed", "obsolete"]
    after = _queue(sandbox, "sp.claim_next(conn, 'host-b', [], 1)")
    assert "host-b" not in {v[3] for v in after.values()}, after
