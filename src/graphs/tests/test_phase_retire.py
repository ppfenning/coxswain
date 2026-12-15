"""The `retire` phase-queue op and the land-queue drop of `cox route retire`, against a real store (sqlite, and
Postgres when COXSWAIN_TEST_PG_URL names one): waiting and ready rows finish `retired`, a claimed row and a claimed
land item are left alone, and a repeat writes nothing."""

import pytest

from harness import landing_store, store_api, store_phases
from harness.store_migrate import open_store

AT = "2026-12-07T12:00:00Z"


@pytest.fixture
def conn(store_url):
    c = open_store(store_url, AT)
    yield c
    c.close()


def _insert(phase: str, seq: int) -> dict:
    return {"op": "insert", "initiative": "ship", "phase": phase, "kind": "build", "repo": "~/src/app", "requires": [],
            "band": 1, "seq": seq}


def _retire(phase: str) -> dict:
    return {"op": "retire", "initiative": "ship", "phase": phase, "reason": "retired by pat: superseded"}


def test_retire_finishes_waiting_and_ready_rows_leaves_a_claimed_one_and_a_repeat_writes_nothing(conn):
    store_phases.apply_changes(conn, [_insert("p0", 0), _insert("p1", 1), _insert("p2", 2)], "chair-loop")
    p = conn.dialect.placeholder
    conn.execute(f"UPDATE phase_queue SET state = 'waiting' WHERE initiative = 'ship' AND phase = {p}", ("p2",))
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert claim is not None and claim.phase == "p0"

    assert store_api.phase_changes_on(conn, [_retire("p0"), _retire("p1"), _retire("p2")], "pat") == 2

    found = {r["phase"]: (r["state"], r["outcome"], r["reason"], r["updated_by"]) for r in store_phases.list_rows(conn)}
    assert found["p0"][:2] == ("claimed", "")
    assert found["p1"] == found["p2"] == ("finished", "retired", "retired by pat: superseded", "pat")
    assert store_api.phase_changes_on(conn, [_retire("p1"), _retire("p2")], "pat") == 0


def _drop(conn, ident: str, reason: str) -> bool:
    return landing_store.finish_removed(conn, ident, now=AT, reason=reason, end="done", take_lapsed=False)


def test_a_drop_closes_only_a_queued_land_item(conn):
    ident = landing_store.item_id(landing_store.INITIATIVE_LAND, "ship")
    landing_store.enqueue(conn, landing_store.INITIATIVE_LAND, "ship", repo="", now=AT)
    assert _drop(conn, ident, "retired by pat: superseded")
    item = landing_store.get_item(conn, ident)
    assert item is not None and (item["state"], item["reason"]) == ("done", "retired by pat: superseded")
    assert not _drop(conn, ident, "again")
    assert landing_store.claimable(landing_store.list_items(conn), AT) == []

    landing_store.enqueue(conn, landing_store.INITIATIVE_LAND, "other", repo="", now=AT)
    other = landing_store.item_id(landing_store.INITIATIVE_LAND, "other")
    assert landing_store.claim(conn, other, "lander-1", now=AT, lease_until="2026-12-07T13:00:00Z")
    assert not _drop(conn, other, "retired")
    assert landing_store.get_item(conn, other)["state"] == "claimed"
