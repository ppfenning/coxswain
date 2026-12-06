"""The chair's queue pass settles the row of a phase whose tasks were all dropped, end to end, against a real Postgres.

The initiative holds one task, dropped, in the revision phase `revise-1`, imported into the store by `cox route
store-fill`; its phase row is finished `failed`, as the incident left it after three launches that could not route. The
installed `cox chair run --once` reads the queue, plans and applies: the row is finished `approved` with the all-dropped
reason, and a second tick changes nothing. A row of the same shape held by a live claim is left to its worker: no tick
changes it. Beside an initiative review that finished `revised` in round 1, waiting on `revise-1`, the same tick that
settles `revise-1` makes the review claimable again for its round 2.
"""

from __future__ import annotations

import json

import pytest

from smoke import plan
from smoke.conftest import TEAM

psycopg = pytest.importorskip("psycopg")

INITIATIVE, PHASE = "ship", "revise-1"
REASON = "every task of the phase was dropped"

INSERT = """import json
from harness import store_phases
from harness.store_dialect import connect
conn = connect({url!r})
try:
    store_phases.apply_changes(conn, [{{"op": "insert", "initiative": "ship", "phase": "revise-1", "repo": "app"}}], "smoke")
    claim = store_phases.claim_next(conn, "host-a", [], 1) if {claim!r} else None
finally:
    conn.close()
print(json.dumps([claim.phase, claim.epoch] if claim else None))
"""


REVIEW = """import json
from harness import initiative_review as ir
from harness import landing_store, store_phases
from harness.store_dialect import connect
from harness.store_steps import put_round, round_row
conn = connect({url!r})
try:
    at = store_phases.store_now(conn)
    landing_store.put_record(conn, {{"initiative": "ship", "repo": "app", "branch": "init/ship", "parent": "main",
                                     "base_sha": "a" * 40, "state": "assembled", "lane_model": "phase",
                                     "phases": {{"p1": {{"state": "merged"}}}}, "created_at": at, "updated_at": at}})
    store_phases.apply_changes(conn, [{{"op": "insert", "initiative": "ship", "phase": ir.QUEUE_PHASE, "kind": ir.KIND,
                                        "repo": "app", "base_ref": "init/ship"}}], "smoke")
    claim = store_phases.claim_next(conn, "host-a", [], 1)
    put_round(conn, round_row(initiative="ship", phase=ir.ROUNDS_PHASE, round_=1, verdict="revise", reason="dedupe",
                              head_sha="b" * 40, worker="host-a", claim_epoch=claim.epoch))
    finished = store_phases.finish(conn, claim, "host-a", "revised", "round 1 asked for revise-1")
finally:
    conn.close()
print(json.dumps([claim.phase, finished]))
"""


def _row(sandbox, phase: str = PHASE) -> tuple:
    with psycopg.connect(sandbox.store_url, autocommit=True, connect_timeout=10) as conn:
        return conn.execute("SELECT state, outcome, reason FROM phase_queue WHERE initiative = %s AND phase = %s",
                            (INITIATIVE, phase)).fetchone()


def _tick(sandbox) -> str:
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    return tick.stdout


def _machine(launchable, *, claim: bool, review: bool = False) -> object:
    """A phase-model sandbox with the dropped revision task imported and its phase row stored: finished `failed`, or
    claimed by `host-a` when `claim`. With `review`, the initiative's p1 (one approved task) is merged and its review
    finished `revised` by round 1, waiting on `revise-1`."""
    sandbox = launchable.sandbox
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["policy"] = {"dispatch": {"lane_model": "phase", "lane_prereqs": False}}
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "app"}, "Ship it."))
    fields = {"state": "dropped", "title": "Task t1", "id": "t1", "phase": PHASE, "repo": "app"}
    sandbox.write(f"work/{INITIATIVE}/{PHASE}/t1.md", plan.work_item_text(fields, "Task body"))
    if review:
        merged = {**fields, "state": "approved", "title": "Task t0", "id": "t0", "phase": "p1"}
        sandbox.write(f"work/{INITIATIVE}/p1/t0.md", plan.work_item_text(merged, "Task body"))
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr
    made = sandbox.python_json(INSERT.format(url=sandbox.store_url, claim=claim))
    assert made == ([PHASE, 1] if claim else None), made
    if not claim:
        with psycopg.connect(sandbox.store_url, autocommit=True, connect_timeout=10) as conn:
            conn.execute("UPDATE phase_queue SET state = 'finished', outcome = 'failed', reason = 'routing failed' "
                         "WHERE initiative = %s AND phase = %s", (INITIATIVE, PHASE))
    if review:
        assert sandbox.python_json(REVIEW.format(url=sandbox.store_url)) == ["initiative", True]
    return sandbox


def test_a_tick_settles_a_failed_row_of_an_all_dropped_phase_approved_and_the_next_tick_leaves_it(launchable):
    sandbox = _machine(launchable, claim=False)
    assert _row(sandbox)[:2] == ("finished", "failed")

    out = _tick(sandbox)
    assert _row(sandbox) == ("finished", "approved", REASON), (out, _row(sandbox))

    _tick(sandbox)
    assert _row(sandbox) == ("finished", "approved", REASON)


def test_a_tick_leaves_the_live_claim_of_an_all_dropped_phase_to_its_worker(launchable):
    sandbox = _machine(launchable, claim=True)
    before = _row(sandbox)
    assert before[0] == "claimed", before

    for _ in range(2):
        out = _tick(sandbox)  # the chair offers the settle; the store refuses it for a live claim
        assert _row(sandbox) == before, out


def test_the_tick_that_settles_the_all_dropped_revision_phase_queues_the_initiative_review_s_next_round(launchable):
    sandbox = _machine(launchable, claim=False, review=True)
    assert _row(sandbox, "initiative") == ("finished", "revised", "round 1 asked for revise-1")

    out = _tick(sandbox)
    assert _row(sandbox) == ("finished", "approved", REASON), out
    assert _row(sandbox, "initiative") == ("ready", "", "revise-1 merged into init/ship: round 2 reviews it"), out
