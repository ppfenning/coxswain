"""The landing record and the land queue in the store."""
import pytest

from harness import landing_store as ls
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

T0 = "2026-11-12T10:00:00Z"
T1 = "2026-11-12T10:01:00Z"
T2 = "2026-11-12T10:05:00Z"
T9 = "2026-11-12T11:00:00Z"


@pytest.fixture
def conn(store_url):
    c = connect(store_url)
    migrate(c, T0, default_modules())
    yield c
    c.close()


def _record(initiative="i1", state="building", updated=T0):
    return {"initiative": initiative, "repo": "~/repos/x", "branch": f"init/{initiative}", "parent": "main",
            "base_sha": "a" * 40, "state": state, "phases": {}, "created_at": T0, "updated_at": updated}


def test_a_record_reads_back_as_written_and_a_second_write_replaces_it(conn):
    assert ls.get_record(conn, "i1") is None
    ls.put_record(conn, _record())
    assert ls.get_record(conn, "i1") == _record()
    changed = {**_record(state="assembled", updated=T1), "phases": {"p1": {"state": "merged", "merge_sha": "b" * 40}}}
    ls.put_record(conn, changed)
    assert ls.get_record(conn, "i1") == changed
    assert conn.query_all("SELECT initiative, state, created_at, updated_at FROM landing_records") == [("i1", "assembled", T0, T1)]


def test_records_list_by_initiative_and_filter_by_state(conn):
    ls.put_record(conn, _record("b", "landed"))
    ls.put_record(conn, _record("a"))
    assert [r["initiative"] for r in ls.list_records(conn).records] == ["a", "b"]
    assert [r["initiative"] for r in ls.list_records(conn, states=("landed",)).records] == ["b"]
    ls.delete_record(conn, "a")
    assert [r["initiative"] for r in ls.list_records(conn).records] == ["b"]


def _put_raw(conn, initiative, record_json, state="building"):
    p = conn.dialect.placeholder
    conn.execute(f"INSERT INTO landing_records (initiative, repo, state, record_json, created_at, updated_at) "
                 f"VALUES ({p}, 'r', {p}, {p}, {p}, {p})", (initiative, state, record_json, T0, T0))


def test_one_malformed_row_is_listed_apart_and_stops_only_its_own_initiatives_reads(conn):
    """The bug: one row that did not read made `list_records` raise for the whole table."""
    ls.put_record(conn, _record("a"))
    _put_raw(conn, "b", '{"initiative": "b", "phases": [1]}')
    ls.put_record(conn, _record("c", "landed"))
    table = ls.list_records(conn)
    assert [r["initiative"] for r in table.records] == ["a", "c"]
    assert [(u.initiative, "phases" in u.why) for u in table.unreadable] == [("b", True)]
    assert [u.initiative for u in ls.list_records(conn, states=("building",)).unreadable] == ["b"], "the state column still filters"
    assert ls.list_records(conn, states=("landed",)).unreadable == ()
    assert ls.get_record(conn, "a") == _record("a")
    with pytest.raises(ls.UnreadableRecord, match="landing record of b cannot be read") as raised:
        ls.get_record(conn, "b")
    assert raised.value.unreadable.initiative == "b"
    assert ls.has_record(conn, "b") and ls.has_record(conn, "a") and not ls.has_record(conn, "z")
    assert ls.read_record(conn, "z") is None


def test_a_notice_is_remembered_by_key_until_it_is_forgotten(conn):
    assert ls.told(conn, "unreadable:") == {}
    ls.remember(conn, "unreadable:b", "reason one", T0)
    ls.remember(conn, "other:x", "elsewhere", T0)
    assert ls.told(conn, "unreadable:") == {"unreadable:b": "reason one"}
    ls.remember(conn, "unreadable:b", "reason two", T1)
    assert ls.told(conn, "unreadable:") == {"unreadable:b": "reason two"}
    ls.forget(conn, "unreadable:b")
    assert ls.told(conn, "unreadable:") == {} and ls.told(conn, "other:") == {"other:x": "elsewhere"}


def test_item_ids_are_one_per_phase_merge_and_one_per_initiative_land():
    assert ls.item_id(ls.PHASE_MERGE, "i1", "p2") == "phase_merge:i1:p2"
    assert ls.item_id(ls.INITIATIVE_LAND, "i1", "p2") == "initiative_land:i1"
    with pytest.raises(ValueError, match="land queue kind"):
        ls.item_id("phase_pr", "i1")


def test_enqueueing_twice_queues_once(conn):
    assert ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0, reason="phase built") is True
    assert ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T1, reason="sweep") is False
    [item] = ls.list_items(conn)
    assert (item["id"], item["state"], item["reason"], item["queued_at"], item["attempts"]) == (
        "phase_merge:i1:p1", "queued", "phase built", T0, 0,
    )


def test_only_one_worker_claims_an_item_and_the_other_is_refused(conn):
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0)
    ident = ls.item_id(ls.PHASE_MERGE, "i1", "p1")
    assert ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2) is True
    assert ls.claim(conn, ident, "lander-b", now=T1, lease_until=T2) is False
    item = ls.get_item(conn, ident)
    assert (item["state"], item["claimed_by"], item["attempts"]) == ("claimed", "lander-a", 1)


def test_an_item_whose_worker_died_is_reclaimed_once_its_lease_lapses(conn):
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0)
    ident = ls.item_id(ls.PHASE_MERGE, "i1", "p1")
    assert ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    assert ls.claim(conn, ident, "lander-b", now=T1, lease_until=T9) is False, "the lease still stands"
    assert ls.claim(conn, ident, "lander-b", now=T9, lease_until="2026-11-12T11:05:00Z") is True
    assert ls.claim(conn, ident, "lander-c", now=T9, lease_until="2026-11-12T11:05:00Z") is False, "reclaimed once"
    assert ls.finish(conn, ident, "lander-a", now=T9) is False, "the dead worker's late answer is ignored"
    assert ls.finish(conn, ident, "lander-b", now=T9) is True
    assert ls.get_item(conn, ident)["state"] == "done"


def test_a_renewed_claim_is_not_reclaimed(conn):
    ls.enqueue(conn, ls.INITIATIVE_LAND, "i1", repo="r", parent="main", now=T0)
    ident = ls.item_id(ls.INITIATIVE_LAND, "i1")
    assert ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    assert ls.renew(conn, ident, "lander-a", now=T2, lease_until="2026-11-12T12:00:00Z") is True
    assert ls.renew(conn, ident, "lander-b", now=T2, lease_until="2026-11-12T12:00:00Z") is False
    assert ls.claim(conn, ident, "lander-b", now=T9, lease_until="2026-11-12T12:00:00Z") is False


GONE = "every task of the phase is dropped"


def _queued(conn, phase="p1"):
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase=phase, repo="r", now=T0)
    return ls.item_id(ls.PHASE_MERGE, "i1", phase)


def test_a_queued_item_finishes_removed_with_its_reason_and_is_no_longer_claimable(conn):
    ident = _queued(conn)
    assert ls.finish_removed(conn, ident, now=T1, reason=GONE) is True
    item = ls.get_item(conn, ident)
    assert (item["state"], item["reason"], item["lease_until"], item["updated_at"]) == ("removed", GONE, "", T1)
    assert ls.claim(conn, ident, "lander-a", now=T9, lease_until=T9) is False


def test_a_claim_whose_lease_lapsed_finishes_removed(conn):
    ident = _queued(conn)
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    assert ls.finish_removed(conn, ident, now=T9, reason=GONE) is True
    assert ls.get_item(conn, ident)["state"] == "removed"


def test_a_live_claim_is_left_to_its_worker(conn):
    ident = _queued(conn)
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T9)
    assert ls.finish_removed(conn, ident, now=T2, reason=GONE) is False
    item = ls.get_item(conn, ident)
    assert (item["state"], item["claimed_by"], item["lease_until"]) == ("claimed", "lander-a", T9)


def test_a_done_item_stays_done(conn):
    ident = _queued(conn)
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    ls.finish(conn, ident, "lander-a", now=T1)
    assert ls.finish_removed(conn, ident, now=T2, reason=GONE) is False
    assert ls.get_item(conn, ident)["state"] == "done"


def test_a_failed_item_stays_failed(conn):
    ident = _queued(conn)
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    ls.fail(conn, ident, "lander-a", now=T1, error="merge conflict")
    assert ls.finish_removed(conn, ident, now=T2, reason=GONE) is False
    assert ls.get_item(conn, ident)["state"] == "failed"


def test_a_failed_item_keeps_its_error_and_history_when_it_is_queued_again(conn):
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0)
    ident = ls.item_id(ls.PHASE_MERGE, "i1", "p1")
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    assert ls.fail(conn, ident, "lander-a", now=T1, error="merge conflict in src/a.py") is True
    failed = ls.get_item(conn, ident)
    assert (failed["state"], failed["last_error"], failed["lease_until"]) == ("failed", "merge conflict in src/a.py", "")
    assert ls.claim(conn, ident, "lander-b", now=T9, lease_until=T9) is False, "failed stays failed until queued again"
    assert ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T2, reason="rectify task approved") is True
    again = ls.get_item(conn, ident)
    # It keeps its first queueing: an item that fails and is queued again every pass still ages for the queue alarm.
    assert (again["state"], again["queued_at"], again["attempts"], again["last_error"]) == (
        "queued", T0, 1, "merge conflict in src/a.py",
    )


def test_a_done_item_queued_again_is_new_work_and_counts_from_now(conn):
    ls.enqueue(conn, ls.INITIATIVE_LAND, "i1", repo="r", parent="main", now=T0)
    ident = ls.item_id(ls.INITIATIVE_LAND, "i1")
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    assert ls.finish(conn, ident, "lander-a", now=T1) is True
    assert ls.enqueue(conn, ls.INITIATIVE_LAND, "i1", repo="r", parent="main", now=T2) is True
    assert ls.get_item(conn, ident)["queued_at"] == T2


@pytest.mark.parametrize(("state", "queued_at", "expected"), [
    ("failed", "2026-11-17T10:00:00Z", "2026-11-17T10:00:00Z"),
    ("failed", "", "2026-11-17T12:00:00Z"),
    ("done", "2026-11-17T10:00:00Z", "2026-11-17T12:00:00Z"),
])
def test_requeued_at_keeps_a_failed_items_first_queueing(conn, state, queued_at, expected):
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0)
    ident = ls.item_id(ls.PHASE_MERGE, "i1", "p1")
    p = conn.dialect.placeholder
    conn.execute(f"UPDATE land_queue SET state = {p}, queued_at = {p} WHERE id = {p}", (state, queued_at, ident))
    assert ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now="2026-11-17T12:00:00Z") is True
    assert ls.get_item(conn, ident)["queued_at"] == expected


def test_enqueue_with_retry_resets_attempts_and_last_error(conn):
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0)
    ident = ls.item_id(ls.PHASE_MERGE, "i1", "p1")
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    assert ls.fail(conn, ident, "lander-a", now=T1, error="conflict") is True
    assert ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T2, retry=True) is True
    again = ls.get_item(conn, ident)
    assert (again["state"], again["queued_at"], again["attempts"], again["last_error"]) == ("queued", T0, 0, "")


def test_a_released_item_goes_back_to_queued_without_counting_an_attempt(conn):
    ls.enqueue(conn, ls.INITIATIVE_LAND, "i1", repo="r", parent="main", now=T0)
    ident = ls.item_id(ls.INITIATIVE_LAND, "i1")
    ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
    assert ls.release(conn, ident, "lander-a", now=T1, error="main is landing another initiative") is True
    item = ls.get_item(conn, ident)
    assert (item["state"], item["attempts"], item["claimed_by"]) == ("queued", 0, "")


def test_claimable_is_oldest_first_and_includes_lapsed_claims(conn):
    ls.enqueue(conn, ls.PHASE_MERGE, "i2", phase="p1", repo="r", now=T1)
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0)
    ls.enqueue(conn, ls.PHASE_MERGE, "i3", phase="p1", repo="r", now=T0)
    ls.claim(conn, "phase_merge:i3:p1", "lander-a", now=T1, lease_until=T2)
    items = ls.list_items(conn)
    assert [i["id"] for i in ls.claimable(items, T1)] == ["phase_merge:i1:p1", "phase_merge:i2:p1"]
    assert [i["id"] for i in ls.claimable(items, T9)] == ["phase_merge:i1:p1", "phase_merge:i3:p1", "phase_merge:i2:p1"]
    assert ls.oldest_waiting(items)["id"] == "phase_merge:i1:p1"
    assert ls.oldest_waiting([]) is None


def test_enqueue_leaves_claimed_and_queued_items_untouched_and_requeues_removed(conn):
    ident = ls.item_id(ls.PHASE_MERGE, "i1", "p1")
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0, reason="first")
    assert ls.claim(conn, ident, "lander-a", now=T1, lease_until=T9) is True
    assert ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p1", repo="r2", now=T2, reason="sweep") is False
    claimed = ls.get_item(conn, ident)
    assert (claimed["state"], claimed["claimed_by"], claimed["lease_until"], claimed["repo"]) == (
        "claimed", "lander-a", T9, "r",
    )

    ident_removed = ls.item_id(ls.PHASE_MERGE, "i1", "p2")
    ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p2", repo="r", now=T0)
    assert ls.finish_removed(conn, ident_removed, now=T1, reason="dropped") is True
    assert ls.enqueue(conn, ls.PHASE_MERGE, "i1", phase="p2", repo="r2", now=T2, reason="readded") is True
    requeued = ls.get_item(conn, ident_removed)
    assert (requeued["state"], requeued["queued_at"], requeued["repo"], requeued["reason"]) == (
        "queued", T2, "r2", "readded",
    )


def test_enqueue_uses_single_atomic_upsert_and_handles_concurrent_claim_without_clobber(tmp_path):
    from harness.store_dialect import POSTGRES, Connection, forbidden_constructs

    url = f"sqlite:///{tmp_path / 'race.db'}"
    c1 = connect(url)
    c2 = connect(url)
    try:
        migrate(c1, T0, default_modules())
        ident = ls.item_id(ls.PHASE_MERGE, "i1", "p1")
        assert ls.enqueue(c1, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0) is True
        assert ls.claim(c1, ident, "lander-a", now=T1, lease_until=T2) is True
        assert ls.fail(c1, ident, "lander-a", now=T1, error="conflict") is True

        # Simulate another session re-enqueueing and claiming before c2's enqueue statement executes.
        real_exec = c2.execute
        raced = False

        def interleave(sql, params=()):
            nonlocal raced
            if not raced:
                raced = True
                assert ls.enqueue(c1, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T2, reason="c1") is True
                assert ls.claim(c1, ident, "lander-b", now=T2, lease_until=T9) is True
            return real_exec(sql, params)

        c2.execute = interleave  # type: ignore[method-assign]
        assert ls.enqueue(c2, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T2, reason="c2") is False
        item = ls.get_item(c1, ident)
        assert (item["state"], item["claimed_by"], item["lease_until"]) == ("claimed", "lander-b", T9)
    finally:
        c1.close()
        c2.close()

    sent: list[tuple[str, tuple[object, ...]]] = []

    class _FakeCur:
        rowcount = 1

        def execute(self, sql, params=()):
            sent.append((sql, tuple(params)))

        def fetchall(self):
            return []

    class _FakeRaw:
        def cursor(self):
            return _FakeCur()

        def rollback(self):
            pass

        def close(self):
            pass

    pg = Connection(_FakeRaw(), POSTGRES)
    assert ls.enqueue(pg, ls.PHASE_MERGE, "i1", phase="p1", repo="r", now=T0, reason="built") is True
    assert len(sent) == 1
    sql, params = sent[0]
    assert forbidden_constructs(sql) == ()
    assert sql.count("%s") == len(params) and "?" not in sql
    assert "ON CONFLICT (id) DO UPDATE SET" in sql
    assert "WHERE land_queue.state NOT IN ('queued', 'claimed')" in sql
