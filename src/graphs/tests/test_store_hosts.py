import pytest

from harness import store_hosts
from harness.store_hosts import (
    _merge_login,
    host_beat,
    host_delete,
    host_list,
    host_set_state,
    host_upsert,
    update_host_login,
)

NOW1 = "2026-10-12T00:00:00Z"
NOW2 = "2026-10-12T01:00:00Z"


@pytest.fixture
def conn(store_conn):
    host_upsert(store_conn, "alpha", "ssh://alpha", 2, "active", "operator", NOW1)
    host_beat(store_conn, "alpha", {"cox": "1.2.3"}, NOW1)
    return store_conn


def test_merge_login_keeps_other_keys_overwrites_shared_ones_and_mutates_nothing():
    versions = {"cox": "1.2.3", "login_ok": False}
    login = {"login_ok": True, "check": "ssh true"}
    assert _merge_login(versions, login) == {"cox": "1.2.3", "login_ok": True, "check": "ssh true"}
    assert versions == {"cox": "1.2.3", "login_ok": False}
    assert login == {"login_ok": True, "check": "ssh true"}


def test_update_host_login_merges_into_versions_and_leaves_every_other_column(conn):
    before = host_list(conn)[0]
    login = {"login_ok": True, "login_checked_at": NOW2, "check": "ssh true"}
    assert update_host_login(conn, "alpha", login) is True
    after = host_list(conn)[0]
    assert after["versions_json"] == {"cox": "1.2.3", **login}
    assert {k: v for k, v in after.items() if k != "versions_json"} == {
        k: v for k, v in before.items() if k != "versions_json"
    }
    assert after["beat_at"] == NOW1


def test_a_second_login_update_overwrites_the_earlier_values(conn):
    update_host_login(conn, "alpha", {"login_ok": True, "login_checked_at": NOW1, "check": "first"})
    assert update_host_login(conn, "alpha", {"login_ok": False, "login_checked_at": NOW2, "check": "second"}) is True
    assert host_list(conn)[0]["versions_json"] == {
        "cox": "1.2.3",
        "login_ok": False,
        "login_checked_at": NOW2,
        "check": "second",
    }


def test_beat_on_an_unreachable_host_sets_it_active_by_beat_with_host_back_at(conn):
    host_set_state(conn, "alpha", "unreachable", "chair", NOW1)
    row = host_beat(conn, "alpha", {"cox": "1.2.4"}, NOW2)
    assert row["state"] == "active"
    assert row["updated_by"] == "beat"
    assert row["updated_at"] == NOW2
    assert row["versions_json"] == {"cox": "1.2.4", "host_back_at": NOW2}


@pytest.mark.parametrize("state", ["draining", "offline", "deploy_only"])
def test_beat_on_a_host_in_another_state_leaves_it_unchanged(conn, state):
    host_set_state(conn, "alpha", state, "operator", NOW1)
    row = host_beat(conn, "alpha", {"cox": "1.2.4"}, NOW2)
    assert (row["state"], row["updated_by"], row["updated_at"]) == (state, "operator", NOW1)
    assert "host_back_at" not in row["versions_json"]


def test_beat_does_not_override_a_state_set_after_its_read(conn, monkeypatch):
    host_set_state(conn, "alpha", "unreachable", "chair", NOW1)
    stale = store_hosts._find(conn, "alpha")
    host_set_state(conn, "alpha", "draining", "operator", NOW1)
    reads = [stale]
    real = store_hosts._find
    monkeypatch.setattr(store_hosts, "_find", lambda c, n: reads.pop() if reads else real(c, n))
    row = host_beat(conn, "alpha", {"cox": "1.2.4"}, NOW2)
    assert (row["state"], row["updated_by"]) == ("draining", "operator")
    assert "host_back_at" not in row["versions_json"]
    assert row["beat_at"] == NOW2


def test_a_second_return_overwrites_the_earlier_host_back_at(conn):
    host_set_state(conn, "alpha", "unreachable", "chair", NOW1)
    host_beat(conn, "alpha", {"cox": "1.2.4"}, NOW1)
    host_set_state(conn, "alpha", "unreachable", "chair", NOW1)
    row = host_beat(conn, "alpha", {"cox": "1.2.4"}, NOW2)
    assert (row["state"], row["versions_json"]["host_back_at"]) == ("active", NOW2)


def test_host_back_at_survives_a_second_beat(conn):
    host_set_state(conn, "alpha", "unreachable", "chair", NOW1)
    host_beat(conn, "alpha", {"cox": "1.2.4"}, NOW1)
    row = host_beat(conn, "alpha", {"cox": "1.2.4"}, NOW2)
    assert row["state"] == "active"
    assert row["versions_json"]["host_back_at"] == NOW1


def test_set_state_accepts_unreachable(conn):
    assert host_set_state(conn, "alpha", "unreachable", "chair", NOW2)["state"] == "unreachable"


def test_an_unknown_host_returns_false_and_creates_no_row(store_conn):
    assert update_host_login(store_conn, "ghost", {"login_ok": True}) is False
    assert store_conn.query_all("SELECT COUNT(*) FROM hosts") == [(0,)]


def test_delete_removes_a_draining_host_and_returns_its_row_as_it_was(conn):
    drained = host_set_state(conn, "alpha", "draining", "operator", NOW2)
    assert host_delete(conn, "alpha") == drained
    assert host_list(conn) == []


@pytest.mark.parametrize("state", ["active", "offline", "deploy_only", "unreachable"])
def test_delete_keeps_a_host_that_is_not_draining(conn, state):
    host_set_state(conn, "alpha", state, "operator", NOW2)
    assert host_delete(conn, "alpha") is None
    assert [r["name"] for r in host_list(conn)] == ["alpha"]


def test_delete_of_an_unknown_host_is_none(conn):
    assert host_delete(conn, "ghost") is None
    assert [r["name"] for r in host_list(conn)] == ["alpha"]


def test_host_upsert_keeps_existing_beat_at_and_versions_json_and_update_login_locks_for_update(conn):
    from harness.store_dialect import POSTGRES, Connection, json_text

    row = host_upsert(conn, "alpha", "ssh://alpha-new", 4, "draining", "ops", NOW2)
    assert (row["ssh"], row["capacity"], row["state"], row["beat_at"], row["versions_json"]) == (
        "ssh://alpha-new", 4, "draining", NOW1, {"cox": "1.2.3"},
    )
    assert host_list(conn)[0] == row

    # Postgres SQL shape: host_upsert excludes beat_at/versions_json from DO UPDATE SET; update_host_login locks FOR UPDATE.
    sent: list[str] = []

    class _FakeCur:
        rowcount = 1

        def __init__(self):
            self._rows = []

        def execute(self, sql, params=()):
            sent.append(sql)
            if sql.startswith("SELECT "):
                self._rows = [("alpha", "ssh://a", 2, "active", NOW1, json_text({"cox": "1.2.3"}), NOW1, "ops")]
            else:
                self._rows = []

        def fetchall(self):
            return self._rows

    class _FakeRaw:
        def cursor(self):
            return _FakeCur()

        def rollback(self):
            pass

        def close(self):
            pass

    pg = Connection(_FakeRaw(), POSTGRES, begin="BEGIN")
    host_upsert(pg, "alpha", "ssh://a", 3, "active", "ops", NOW2)
    upsert_sql = next(s for s in sent if "ON CONFLICT (name) DO UPDATE SET" in s)
    update_clause = upsert_sql.split("DO UPDATE SET", 1)[1]
    assert "beat_at" not in update_clause and "versions_json" not in update_clause

    sent.clear()
    assert update_host_login(pg, "alpha", {"login_ok": True}) is True
    assert any("FROM hosts WHERE name = %s FOR UPDATE" in s for s in sent)
