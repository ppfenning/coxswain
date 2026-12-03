"""A build that ends patch_empty, whose own checks pass on the phase branch, is settled as dropped, not quarantined."""

# ruff: noqa: F811  (cart and repo are imported fixtures that each test takes by name)

from __future__ import annotations

from datetime import UTC, datetime

from harness import store_queue
from harness.epic_triage import buildable
from harness.store_migrate import open_store
from harness.store_write import Store
from tests.test_epic_driver import cart, drive, initiative, repo  # noqa: F401 -- cart and repo are fixtures
from tests.test_epic_stale_base import FailingBuild

TASK = "t1-probe"
EMPTY = "node 'build' failed: patch_empty"


def _work(verify: list[str]) -> dict:
    work = initiative(two_phases=False)
    probe = {**work["items"][0], "surfaces": ["README.md"], "verify": verify}
    return {**work, "items": [probe]}


def _drive(repo, cart, tmp_path, verify: list[str]):
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = FailingBuild(EMPTY)
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=_work(verify), store=store, run_id="epic-settle")
    return result, store


def _row(store: Store) -> dict:
    return next(r for r in store_queue.read(store.conn, "demo-initiative") if r["task_id"] == TASK)


def test_a_patch_empty_build_whose_checks_pass_is_settled_as_dropped(repo, cart, tmp_path) -> None:
    result, store = _drive(repo, cart, tmp_path, ["true"])

    row = _row(store)
    assert row["state"] == "dropped"
    assert "verify-1" in row["extra"]["settled_reason"]
    assert not [q for q in result["quarantined"] if q["id"] == TASK]
    assert store.conn.query_one(f"SELECT kind FROM attempts WHERE task_id = '{TASK}'") is None


def test_a_task_needing_the_settled_one_is_then_buildable() -> None:
    items = [
        {"id": TASK, "phase": "p1-foundations", "state": "dropped", "needs": []},
        {"id": "t3-cutover", "phase": "p2-rollout", "state": "ready", "needs": [TASK]},
    ]
    assert [i["id"] for i in buildable(items, "p2-rollout", {})] == ["t3-cutover"]


def test_a_patch_empty_build_whose_check_fails_is_still_quarantined_as_no_work(repo, cart, tmp_path) -> None:
    result, store = _drive(repo, cart, tmp_path, ["false"])

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
    assert entry["reason"].endswith("patch_empty")
    assert "settled_reason" not in (_row(store).get("extra") or {})
    assert store.conn.query_one(f"SELECT kind FROM attempts WHERE task_id = '{TASK}'")[0] == "no_work"


def test_a_patch_empty_build_with_no_verify_commands_is_still_quarantined(repo, cart, tmp_path) -> None:
    result, _ = _drive(repo, cart, tmp_path, [])

    assert next(q for q in result["quarantined"] if q["id"] == TASK)["kind"] == "no_work"
