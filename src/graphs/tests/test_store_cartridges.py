"""Cartridge snapshots in the store: stored once under their sha and read back whole."""
import pytest

from harness import store_cartridges
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate


@pytest.fixture
def conn(store_url):
    c = connect(store_url)
    migrate(c, "2026-11-12T00:00:00Z", default_modules())
    yield c
    c.close()


def test_a_snapshot_is_stored_once_under_its_sha_and_read_back(conn):
    assert store_cartridges.get(conn, "s1") is None and not store_cartridges.has(conn, "s1")
    assert store_cartridges.put(conn, "s1", "2026-11-12T10:00:00Z", "chair-host", '{"a": 1}') is True
    assert store_cartridges.put(conn, "s1", "2026-11-12T11:00:00Z", "lane-a", '{"a": 2}') is False, "a sha is never rewritten"
    assert store_cartridges.get(conn, "s1") == '{"a": 1}' and store_cartridges.has(conn, "s1")


def _stored(conn):
    return conn.query_all("SELECT sha, at FROM cartridge_snapshots ORDER BY sha", ())


def _two(conn):
    store_cartridges.put(conn, "sha-a", "2026-12-01T00:00:01Z", "chair-host", '{"a": 1}')
    store_cartridges.put(conn, "sha-b", "2026-12-01T00:00:02Z", "chair-host", '{"b": 1}')


def test_touch_moves_a_stored_sha_forward_and_makes_it_the_latest(conn):
    _two(conn)
    assert store_cartridges.latest(conn) == "sha-b"
    store_cartridges.touch(conn, "sha-a", "2026-12-01T00:00:03Z")
    assert [tuple(r) for r in _stored(conn)] == [("sha-a", "2026-12-01T00:00:03Z"), ("sha-b", "2026-12-01T00:00:02Z")]
    assert store_cartridges.latest(conn) == "sha-a"


def test_touch_with_an_earlier_time_changes_nothing(conn):
    _two(conn)
    store_cartridges.touch(conn, "sha-b", "2026-12-01T00:00:01Z")
    store_cartridges.touch(conn, "sha-b", "2026-12-01T00:00:02Z")
    assert [tuple(r) for r in _stored(conn)] == [("sha-a", "2026-12-01T00:00:01Z"), ("sha-b", "2026-12-01T00:00:02Z")]
    assert store_cartridges.latest(conn) == "sha-b"


def test_touch_of_an_unknown_sha_stores_nothing(conn):
    _two(conn)
    store_cartridges.touch(conn, "sha-z", "2026-12-01T00:00:09Z")
    assert [tuple(r) for r in _stored(conn)] == [("sha-a", "2026-12-01T00:00:01Z"), ("sha-b", "2026-12-01T00:00:02Z")]
    assert not store_cartridges.has(conn, "sha-z")
