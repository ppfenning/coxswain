"""A worker's launch of a phase whose tasks were all dropped, end to end, against a real Postgres.

The initiative holds one task, dropped, in phase `revise-1`, imported into the store; its phase row is claimed by the
worker `host-a`. The installed `cox route launch epic --lane-worker` settles the row `finished` and `approved` with
the all-dropped reason and exits 0, where it used to refuse that the initiative has no phase and leave the row to
finish `failed`. A phase no task names is still refused with that message.
"""

from __future__ import annotations

import pytest

from smoke import plan

psycopg = pytest.importorskip("psycopg")

INITIATIVE, PHASE, WORKER = "ship", "revise-1", "host-a"
REASON = "every task of the phase was dropped"

CLAIM = """import json
from harness import store_phases
from harness.store_dialect import connect
conn = connect({url!r})
try:
    store_phases.apply_changes(conn, [{{"op": "insert", "initiative": "ship", "phase": "revise-1", "repo": "app"}}], "smoke")
    claim = store_phases.claim_next(conn, "host-a", [], 1)
finally:
    conn.close()
print(json.dumps([claim.initiative, claim.phase, claim.epoch] if claim else None))
"""


def _launch(sandbox, phase: str, epoch: int):
    return sandbox.cox("route", "launch", "epic", "--local", "--initiative", f"work/{INITIATIVE}", "--phase", phase,
                       "--no-claim", "--lane-worker", WORKER, "--claim-epoch", str(epoch), cwd=sandbox.workspace)


def _row(sandbox) -> tuple:
    with psycopg.connect(sandbox.store_url, autocommit=True, connect_timeout=10) as conn:
        return conn.execute("SELECT state, outcome, reason FROM phase_queue WHERE initiative = %s AND phase = %s",
                            (INITIATIVE, PHASE)).fetchone()


def test_a_launch_of_a_phase_of_only_dropped_tasks_finishes_it_approved_and_an_unknown_phase_is_refused(launchable):
    sandbox = launchable.sandbox  # the fixture that writes the routing profile a launch resolves
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "app"}, "Ship it."))
    fields = {"state": "dropped", "title": "Task t1", "id": "t1", "phase": PHASE, "repo": "app"}
    sandbox.write(f"work/{INITIATIVE}/{PHASE}/t1.md", plan.work_item_text(fields, "Task body"))
    imported = sandbox.cox("route", "store-fill")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    claimed = sandbox.python_json(CLAIM.format(url=sandbox.store_url))
    assert claimed == [INITIATIVE, PHASE, 1], claimed

    refused = _launch(sandbox, "no-such-phase", 1)
    assert refused.returncode == 2 and f"{INITIATIVE} has no phase no-such-phase" in refused.stdout, refused.stdout + refused.stderr
    assert _row(sandbox)[0] == "claimed"

    settled = _launch(sandbox, PHASE, 1)
    assert settled.returncode == 0, settled.stdout + settled.stderr
    assert f"every task of {INITIATIVE}/{PHASE} was dropped" in settled.stdout, settled.stdout
    assert _row(sandbox) == ("finished", "approved", REASON)
