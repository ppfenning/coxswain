"""A failed conflict land is queued again once its initiative branch moves."""
import pytest

from agent_tools.lander import conflict_requeue, ended_in_conflict
from harness import landing_store as ls
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

T0 = "2026-12-01T10:00:00Z"
T1 = "2026-12-01T10:01:00Z"
T2 = "2026-12-01T10:05:00Z"
T9 = "2026-12-01T11:00:00Z"
OLD, NEW = "a" * 40, "b" * 40
CONFLICT = "merging main into init/ship conflicted in src/a.py, src/b.py"


def _item(**fields):
    return {"kind": "initiative_land", "state": "failed", "last_error": CONFLICT, **fields}


def _record(**fields):
    return {"initiative": "ship", "branch": "init/ship", "parent": "main", "state": "conflicted", **fields}


def test_a_land_is_requeued_when_the_branch_left_the_tip_the_conflict_saw():
    assert conflict_requeue(_record(state="building", conflict_tip=OLD), NEW) is True


def test_a_land_is_left_while_the_branch_is_where_the_conflict_saw_it():
    assert conflict_requeue(_record(state="building", conflict_tip=OLD), OLD) is False


def test_a_land_is_requeued_on_any_push_even_while_its_record_stays_conflicted():
    assert conflict_requeue(_record(conflict_tip=OLD), NEW) is True
    assert conflict_requeue(_record(conflict_tip=OLD), OLD) is False
    assert conflict_requeue(_record(), NEW, parent_in_tip=True) is True


def test_a_land_is_requeued_once_the_recheck_cleared_its_record_with_the_branch_unmoved():
    assert conflict_requeue(_record(conflict_tip=OLD), OLD, cleared=True) is True
    assert conflict_requeue(_record(conflict_tip=OLD), OLD, cleared=False) is False


def test_a_conflict_from_before_the_tip_was_kept_is_requeued_once_the_branch_holds_the_parent():
    assert conflict_requeue(_record(state="building"), NEW, parent_in_tip=True) is True
    assert conflict_requeue(_record(state="building"), NEW, parent_in_tip=False) is False


def test_a_branch_that_cannot_be_read_has_not_moved():
    assert conflict_requeue(_record(state="building", conflict_tip=OLD), None, parent_in_tip=True) is False


def test_a_failed_initiative_land_that_a_conflict_ended_is_recognised():
    assert ended_in_conflict(_item()) is True


@pytest.mark.parametrize("item", [
    _item(last_error="gate checks failed on init/ship"),
    _item(last_error="merging main into init/ship failed: no network"),
    _item(last_error=""),
    _item(state="queued"),
    _item(state="done"),
    _item(kind="phase_merge"),
])
def test_only_a_failed_initiative_land_that_a_conflict_ended_is_recognised(item):
    assert ended_in_conflict(item) is False


@pytest.fixture
def conn(tmp_path):
    c = connect(f"sqlite:///{tmp_path / 'store.db'}")
    migrate(c, T0, default_modules())
    yield c
    c.close()


def _failed_land(conn):
    ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo="r", parent="main", now=T0)
    ident = ls.item_id(ls.INITIATIVE_LAND, "ship")
    for attempt in (1, 2):
        assert ls.claim(conn, ident, "lander-a", now=T1, lease_until=T2)
        assert ls.fail(conn, ident, "lander-a", now=T1, error=CONFLICT)
        if attempt == 1:
            assert ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo="r", parent="main", now=T1)
    return ident


def test_a_land_queued_with_retry_starts_over_and_keeps_its_first_queueing(conn):
    ident = _failed_land(conn)
    assert ls.get_item(conn, ident)["attempts"] == 2
    assert ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo="r", parent="main", now=T9, reason="sweep", retry=True) is True
    row = ls.get_item(conn, ident)
    assert (row["state"], row["attempts"], row["last_error"], row["queued_at"]) == ("queued", 0, "", T0)


def test_a_land_queued_without_retry_keeps_its_attempts_and_error(conn):
    ident = _failed_land(conn)
    assert ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo="r", parent="main", now=T9, reason="sweep") is True
    row = ls.get_item(conn, ident)
    assert (row["state"], row["attempts"], row["last_error"]) == ("queued", 2, CONFLICT)


def test_retry_leaves_a_claimed_land_alone(conn):
    ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo="r", parent="main", now=T0)
    ident = ls.item_id(ls.INITIATIVE_LAND, "ship")
    assert ls.claim(conn, ident, "lander-a", now=T1, lease_until=T9)
    assert ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo="r", parent="main", now=T2, retry=True) is False
    assert (ls.get_item(conn, ident)["state"], ls.get_item(conn, ident)["attempts"]) == ("claimed", 1)
