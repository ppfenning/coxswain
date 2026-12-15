"""`hold_task` moves the task first, so a hold the store refuses leaves no hold reason on the row.

The reason used to be written before the move. A hold refused by a concurrent state change then left a mark on a row
that was never blocked. These cases run on a real in-memory sqlite store with literal inputs and no patching.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from core import workstore
from harness import epic, store_queue, store_work_state
from harness.epic_triage import hold_task
from harness.store_migrate import open_store
from harness.store_write import Store

INITIATIVE = "demo-initiative"
PHASE = "p1-foundations"
TASK = "t1-probe"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _store() -> Store:
    store = Store(open_store("sqlite:///:memory:", _now()))
    store_queue.upsert(store.conn, {
        "initiative": INITIATIVE, "task_id": TASK, "kind": "task", "phase": PHASE, "state": "ready",
        "needs": [], "title": "probe", "surfaces": [], "body": "body", "extra": {},
    })
    return store


def _ctx(tmp_path: Path, store: Store | None, work_state: str) -> epic.Ctx:
    return epic.Ctx(
        repo=tmp_path, cartridge={}, runner=None, specs={}, run_id=f"{INITIATIVE}-1", date="2026-12-05", max_parallel=1,
        ledger_path=tmp_path / "ledger", provider_profile="p", runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt",
        assume=None, fix_attempts=None, initiative_id=INITIATIVE, default_ref="main", environ={}, store=store,
        work_state=work_state,
    )


def _item() -> dict[str, object]:
    return {"id": TASK, "state": "ready", "phase": PHASE}


def _row(store: Store) -> dict:
    return next(r for r in store_queue.read(store.conn, INITIATIVE) if r["task_id"] == TASK)


def test_a_hold_refused_by_a_concurrent_state_change_leaves_no_reason_on_the_row(tmp_path) -> None:
    store = _store()
    moved = store_work_state.set_state(store.conn, INITIATIVE, TASK, "approved", "chair", PHASE, _now(), expected="ready")
    assert not isinstance(moved, store_work_state.Mismatch), moved
    item = _item()
    text, why = hold_task(_ctx(tmp_path, store, "store"), item, "needs a person")
    assert text == workstore.hold_text("needs a person")
    assert why is not None and why.startswith("state move refused")
    row = _row(store)
    assert workstore.HOLD_REASON not in (row["extra"] or {})
    assert row["state"] == "approved"


def test_a_hold_under_store_blocks_the_row_and_writes_the_reason(tmp_path) -> None:
    store = _store()
    item = _item()
    text, why = hold_task(_ctx(tmp_path, store, "store"), item, "needs a person")
    assert (text, why) == (workstore.hold_text("needs a person"), None)
    row = _row(store)
    assert row["state"] == "blocked"
    assert row["extra"][workstore.HOLD_REASON] == text
    assert item["state"] == "blocked"


def test_a_reason_write_that_fails_after_the_move_returns_the_failure(tmp_path) -> None:
    store = _store()
    store.conn.execute(
        "CREATE TRIGGER refuse_hold_reason BEFORE UPDATE ON work_items "
        f"WHEN NEW.extra_json LIKE '%{workstore.HOLD_REASON}%' BEGIN SELECT RAISE(ABORT, 'reason refused'); END"
    )
    item = _item()
    text, why = hold_task(_ctx(tmp_path, store, "store"), item, "needs a person")
    assert text == workstore.hold_text("needs a person")
    assert why is not None and "reason refused" in why
    row = _row(store)
    assert row["state"] == "blocked"
    assert workstore.HOLD_REASON not in (row["extra"] or {})
    assert not workstore.is_held(row)


def test_a_hold_under_files_moves_the_task_and_returns_no_reason_failure(tmp_path) -> None:
    item = _item()
    text, why = hold_task(_ctx(tmp_path, None, "files"), item, "needs a person")
    assert (text, why) == (workstore.hold_text("needs a person"), None)
    assert item["state"] == "blocked"
