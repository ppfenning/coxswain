"""`store_phases.removal_plan`, `plan_removal` and `finish_removed`: a removal finishes the unheld `phase_queue` rows as
`removed` with the operator's reason, and leaves a live claim alone."""

import pytest

from harness import store_phases
from harness.store_migrate import open_store

AT = "2026-12-02T00:00:00Z"
PAST = "2000-01-01T00:00:00Z"
FUTURE = "2099-01-01T00:00:00Z"


def _r(phase, state, lease="", by="", initiative="ship"):
    return {"initiative": initiative, "phase": phase, "state": state, "lease_until": lease, "claimed_by": by}


def test_removal_plan_takes_unheld_rows_and_names_live_claims():
    rows = [
        _r("ready", "ready"), _r("wait", "waiting"), _r("lapsed", "claimed", PAST, "host-b"),
        _r("live", "claimed", FUTURE, "host-a"), _r("done", "finished"), _r("gone", "cancelled"),
        _r("other", "ready", initiative="elsewhere"),
    ]
    free, live = store_phases.removal_plan(rows, "ship", AT)
    assert free == [("ship", "ready"), ("ship", "wait"), ("ship", "lapsed")]
    assert live == [(("ship", "live"), "host-a")]
    assert store_phases.removal_plan([], "ship", AT) == ([], [])


def test_removal_plan_takes_a_built_row_of_the_removed_initiative_only():
    rows = [_r("parked", "built"), _r("other", "built", initiative="elsewhere")]
    assert store_phases.removal_plan(rows, "ship", AT) == ([("ship", "parked")], [])


@pytest.fixture
def conn(store_url):
    c = open_store(store_url, AT)
    yield c
    c.close()


def _change(phase):
    return {"op": "insert", "initiative": "ship", "phase": phase, "kind": "build", "repo": "r", "requires": [], "band": 1, "seq": 0}


def test_finish_removed_finishes_the_ready_row_and_leaves_the_claimed_one(conn):
    store_phases.apply_changes(conn, [_change("p1"), _change("p2")], "chair")
    claim = store_phases.claim_next(conn, "host-a", [], 1)
    assert claim is not None
    held, free = claim.phase, "p2" if claim.phase == "p1" else "p1"
    assert store_phases.plan_removal(conn, "ship")[1] == [(("ship", held), "host-a")]
    assert store_phases.finish_removed(conn, "ship", "op", "obsolete") == 1
    row = store_phases.get_row(conn, "ship", free)
    assert (row["state"], row["outcome"], row["reason"], row["updated_by"]) == ("finished", "removed", "obsolete", "op")
    assert store_phases.get_row(conn, "ship", held)["state"] == "claimed"
    assert store_phases.claim_next(conn, "host-b", [], 1) is None
    assert store_phases.finish_removed(conn, "ship", "op", "obsolete") == 0


def test_finish_removed_finishes_a_built_row_the_chair_would_queue_again(conn):
    store_phases.apply_changes(conn, [_change("p1")], "chair")
    p = conn.dialect.placeholder
    conn.execute(f"UPDATE phase_queue SET state = 'built', lease_until = '' WHERE initiative = {p} AND phase = {p}", ("ship", "p1"))
    assert store_phases.finish_removed(conn, "ship", "op", "obsolete") == 1
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["outcome"], row["reason"]) == ("finished", "removed", "obsolete")
    assert store_phases.claim_next(conn, "host-a", [], 1) is None
