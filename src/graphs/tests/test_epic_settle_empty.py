"""A build that ends patch_empty, whose own checks pass on the phase branch, is settled as dropped, not quarantined."""

# ruff: noqa: F811  (cart and repo are imported fixtures that each test takes by name)

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness import store_queue, work_mirror
from harness.cause_rule import classify_cause
from harness.epic import _upsert_row
from harness.epic_context import StoreRetry
from harness.epic_triage import drop_task
from harness.stale_base import failing_check_reason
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


def _drive(repo, cart, tmp_path, verify: list[str], work: dict | None = None, work_state: str = "files"):
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = FailingBuild(EMPTY)
    result, _ = drive(
        repo, cart, tmp_path, runner=runner, work=work or _work(verify), store=store, run_id="epic-settle",
        work_state=work_state,
    )
    return result, store


def _row(store: Store, task: str = TASK) -> dict:
    return next(r for r in store_queue.read(store.conn, "demo-initiative") if r["task_id"] == task)


def test_a_patch_empty_build_whose_checks_pass_is_settled_as_dropped(repo, cart, tmp_path) -> None:
    result, store = _drive(repo, cart, tmp_path, ["true"])

    row = _row(store)
    assert row["state"] == "dropped"
    assert "verify-1" in row["extra"]["settled_reason"]
    assert not [q for q in result["quarantined"] if q["id"] == TASK]
    assert store.conn.query_one(f"SELECT kind FROM attempts WHERE task_id = '{TASK}'") is None


def test_settling_a_task_frees_the_tasks_that_needed_it(repo, cart, tmp_path) -> None:
    work = initiative()  # t3-cutover (p2) needs t1-probe (p1)
    probe = {**work["items"][0], "surfaces": ["README.md"], "verify": ["true"]}
    _, store = _drive(repo, cart, tmp_path, [], work={**work, "items": [probe, *work["items"][1:]]}, work_state="store")

    assert _row(store)["state"] == "dropped"
    assert "t1-probe" not in _row(store, "t3-cutover")["needs"]


def test_a_patch_empty_build_whose_check_fails_is_quarantined_naming_the_check(repo, cart, tmp_path) -> None:
    result, store = _drive(repo, cart, tmp_path, ["echo marker-xyz; false"])

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
    assert "verify-1" in entry["reason"]
    assert "marker-xyz" in entry["reason"]
    assert "patch_empty" not in entry["reason"]
    assert entry["reason"].startswith("empty build:")
    assert classify_cause(entry["kind"], entry["reason"]) == "ticket"
    assert "settled_reason" not in (_row(store).get("extra") or {})
    attempt = store.conn.query_one(f"SELECT kind, reason FROM attempts WHERE task_id = '{TASK}'")
    assert attempt[0] == "no_work"
    assert attempt[1] == entry["reason"]


def test_a_patch_empty_build_with_no_verify_commands_is_still_quarantined(repo, cart, tmp_path) -> None:
    result, _ = _drive(repo, cart, tmp_path, [])

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
    # Deliberate: with no verify command nothing shows the branch satisfies the task, so the raw failure stands.
    assert "patch_empty" in entry["reason"] and not entry["reason"].startswith("empty build:")


@pytest.mark.parametrize("output", ["usage limit reached", "Not logged in"])
def test_a_failing_check_whose_output_prints_a_harness_marker_is_still_the_tickets(output) -> None:
    assert classify_cause("no_work", output) == "harness"
    reason = failing_check_reason("t1", f"verify-1: pytest -q\nexit 1\n{output}")
    assert classify_cause("no_work", reason) == "ticket"


def _file(tmp_path: Path, task: str, state: str, needs: list[str]) -> dict:
    path = tmp_path / f"{task}.md"
    path.write_text(f"---\nid: {task}\nstate: {state}\nneeds: [{', '.join(needs)}]\n---\n", encoding="utf-8")
    return {"id": task, "phase": "p1", "state": state, "needs": needs, "path": str(path)}


def _drop_ctx(store: Store):
    fields = {"store": store, "initiative_id": "i1", "run_id": "run-1", "work_state": "files", "epoch": None,
              "lease_name": None, "retry": StoreRetry(), "items_lock": threading.Lock()}
    return type("Ctx", (), fields)()


def _mirrored(store: Store, items: list[dict]) -> None:
    for item in items:
        _upsert_row(store, work_mirror.item_row("i1", item, "2026-01-01T00:00:00+00:00", "alice"))


# The refusal branch of drop_task is not reachable with real doubles. Tried: no `work_items` row for t1 under work_state
# files. `_move_task` then calls `mirror_write`, which upserts the row, and `store_queue.read` reads the same table, so
# `_update_row` finds it and drop_task returned None, not "no store row for t1". A stale fence refuses earlier, at
# `_move_needs` or `_move_task`, before the reason is written.
# unknown: refusal not reachable without a seam patch


def test_a_settled_reason_write_that_lands_keeps_the_drop_and_the_reason(tmp_path) -> None:
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    items = [_file(tmp_path, "t1", "ready", []), _file(tmp_path, "t2", "ready", ["t1"])]
    _mirrored(store, items)

    assert drop_task(_drop_ctx(store), items, items[0], "the checks pass") is None

    assert items[0]["state"] == "dropped"
    assert items[1]["needs"] == []
    row = next(r for r in store_queue.read(store.conn, "i1") if r["task_id"] == "t1")
    assert row["extra"]["settled_reason"] == "the checks pass"
