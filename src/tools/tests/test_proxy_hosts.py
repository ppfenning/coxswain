from agent_tools.proxy_hosts import DIFFERS, UNVERIFIED, is_listed_host, rows_fresh, store_identity, store_mismatch

OWN = "postgresql://user:one@db-1:5432/cox"


def test_a_host_is_listed_only_when_a_row_carries_its_name():
    rows = [{"name": "host-a", "capacity": 2}]
    assert is_listed_host("host-a", rows)
    assert not is_listed_host("host-b", rows)
    assert not is_listed_host("host-a", [])


def test_the_same_store_with_other_credentials_is_the_same_store():
    assert store_mismatch(OWN, "postgresql://other:two@DB-1:5432/cox") is None


def test_a_different_authority_or_database_differs():
    assert store_mismatch(OWN, "postgresql://user:one@db-1:5433/cox") == DIFFERS
    assert store_mismatch(OWN, "postgresql://user:one@db-2:5432/cox") == DIFFERS
    assert store_mismatch(OWN, "postgresql://user:one@db-1:5432/other") == DIFFERS


def test_an_unknown_identity_is_unverified():
    assert UNVERIFIED == "store unverified"
    for url in (None, "", "  ", "not a url", "postgresql://db-1:notaport/cox"):
        assert store_mismatch(OWN, url) == UNVERIFIED


def test_a_sqlite_store_is_identified_by_its_file():
    assert store_identity("sqlite:///runs/cox.db") == ("", "/runs/cox.db")
    assert store_mismatch("sqlite:///runs/cox.db", "sqlite:///runs/cox.db") is None
    assert store_mismatch("sqlite:///runs/cox.db", "sqlite:///other/cox.db") == DIFFERS


def test_rows_are_fresh_for_thirty_seconds():
    assert not rows_fresh(None, 100.0)
    assert rows_fresh(100.0, 129.0)
    assert not rows_fresh(100.0, 130.0)
