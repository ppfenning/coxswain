from conftest import T0

from harness.store_read import work_items
from harness.store_work_state import ABSENT, Mismatch, set_state
from harness.store_write import upsert_work_item

NOW = "2026-09-25T01:02:03Z"


def seed(conn, state="ready"):
    upsert_work_item(conn, "i1", "t1", "p1", state, ["t0"], T0, "alice")


def row(conn):
    return next(r for r in work_items(conn, "i1") if r["task_id"] == "t1")


def test_no_expected_still_upserts_unconditionally(store_conn):
    seed(store_conn, "done")
    written = set_state(store_conn, "i1", "t1", "ready", "bob", None, NOW)
    assert written["state"] == "ready"
    assert row(store_conn)["state"] == "ready"
    assert set_state(store_conn, "i1", "t2", "ready", "bob", "p2", NOW)["phase"] == "p2"


def test_matching_expected_writes_and_keeps_phase_and_needs(store_conn):
    seed(store_conn)
    written = set_state(store_conn, "i1", "t1", "done", "bob", None, NOW, expected="ready")
    assert written == {
        "initiative": "i1",
        "task_id": "t1",
        "phase": "p1",
        "state": "done",
        "needs": ["t0"],
        "updated_at": NOW,
        "updated_by": "bob",
    }
    assert row(store_conn)["state"] == "done"


def test_mismatched_expected_leaves_the_row_and_reports_the_current_state(store_conn):
    seed(store_conn, "blocked")
    assert set_state(store_conn, "i1", "t1", "done", "bob", None, NOW, expected="ready") == Mismatch("blocked")
    after = row(store_conn)
    assert (after["state"], after["updated_by"], after["updated_at"]) == ("blocked", "alice", T0)


def test_missing_row_under_expected_is_a_mismatch_and_writes_nothing(store_conn):
    assert set_state(store_conn, "i1", "t1", "done", "bob", "p1", NOW, expected="ready") == Mismatch(None)
    assert work_items(store_conn, "i1") == []


def test_missing_row_under_absent_creates_it_when_a_phase_is_given(store_conn):
    written = set_state(store_conn, "i1", "t1", "ready", "bob", "p1", NOW, expected=ABSENT)
    assert written["state"] == "ready" and written["needs"] == []
    assert row(store_conn)["phase"] == "p1"


def test_present_row_under_absent_is_a_mismatch(store_conn):
    seed(store_conn)
    assert set_state(store_conn, "i1", "t1", "done", "bob", "p1", NOW, expected=ABSENT) == Mismatch("ready")
    assert row(store_conn)["state"] == "ready"


def test_missing_row_under_absent_without_a_phase_writes_nothing(store_conn):
    assert set_state(store_conn, "i1", "t1", "ready", "bob", None, NOW, expected=ABSENT) is None
    assert work_items(store_conn, "i1") == []


def test_no_expected_updates_state_atomically_without_overwriting_concurrent_phase_or_needs(tmp_path):
    from contextlib import contextmanager

    from harness.store_dialect import POSTGRES, Connection, connect, forbidden_constructs
    from harness.store_migrate import default_modules, migrate

    url = f"sqlite:///{tmp_path / 'race.db'}"
    c1 = connect(url)
    c2 = connect(url)
    try:
        migrate(c1, T0, default_modules())
        seed(c1, "ready")

        # Interleave a phase/needs update from c1 right before c2 enters its transaction.
        real_tx = c2.transaction
        raced = False

        @contextmanager
        def interleave_tx():
            nonlocal raced
            if not raced:
                raced = True
                upsert_work_item(c1, "i1", "t1", "p2", "ready", ["t0", "t9"], T0, "alice")
            with real_tx() as tx:
                yield tx

        c2.transaction = interleave_tx  # type: ignore[method-assign]
        written = set_state(c2, "i1", "t1", "approved", "bob", "p-ignored", NOW)
        assert (written["state"], written["phase"], written["needs"]) == ("approved", "p2", ["t0", "t9"])
        after = row(c1)
        assert (after["state"], after["phase"], after["needs"]) == ("approved", "p2", ["t0", "t9"])
    finally:
        c1.close()
        c2.close()

    # Postgres SQL shape for expected=None with phase=None and phase='p1'.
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

    pg = Connection(_FakeRaw(), POSTGRES, begin="BEGIN")
    set_state(pg, "i1", "t1", "done", "bob", None, NOW)
    set_state(pg, "i1", "t1", "done", "bob", "p1", NOW)
    writes = [(s, p) for s, p in sent if s.startswith(("UPDATE ", "INSERT "))]
    assert len(writes) == 2
    assert writes[0][0].startswith("UPDATE work_items SET state = %s, updated_at = %s, updated_by = %s ")
    assert "ON CONFLICT (initiative, task_id) DO UPDATE SET state = excluded.state" in writes[1][0]
    assert "phase = excluded.phase" not in writes[1][0] and "needs_json = excluded.needs_json" not in writes[1][0]
    for sql, params in writes:
        assert forbidden_constructs(sql) == ()
        assert sql.count("%s") == len(params) and "?" not in sql
