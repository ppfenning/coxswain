"""A build that ends patch_empty, whose own checks pass on the phase branch, is settled as dropped, not quarantined."""

# ruff: noqa: F811  (cart and repo are imported fixtures that each test takes by name)

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest

from harness import epic, store_queue
from harness.cause_rule import classify_cause
from harness.checks import quarantine_reason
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
    assert entry["reason"].startswith("empty build:")
    assert "no verify command" in entry["reason"]
    assert classify_cause(entry["kind"], entry["reason"]) == "ticket"


def test_a_patch_empty_build_whose_check_cannot_run_is_quarantined_as_a_harness_fault(repo, cart, tmp_path) -> None:
    result, _ = _drive(repo, cart, tmp_path, ["no-such-command-xyz"])

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["reason"].startswith("harness fault:")
    assert classify_cause(entry["kind"], entry["reason"]) == "harness"


def test_a_timed_out_check_on_an_empty_build_is_a_harness_fault_not_the_tickets() -> None:
    reason = quarantine_reason([{"name": "verify-1", "passed": False, "outcome": "timed_out", "error": "harness fault: check 'verify-1' timed out after 5s"}])
    assert classify_cause("no_work", reason or "") == "harness"


@pytest.mark.parametrize("output", ["usage limit reached", "Not logged in"])
def test_a_failing_check_whose_output_prints_a_harness_marker_is_still_the_tickets(output) -> None:
    assert classify_cause("no_work", output) == "harness"
    reason = failing_check_reason("t1", f"verify-1: pytest -q\nexit 1\n{output}")
    assert classify_cause("no_work", reason) == "ticket"


def test_drop_task_with_a_reason_leaves_the_row_dropped_with_the_reason_and_frees_dependents(tmp_path) -> None:
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    items = [{**i, "needs": list(i["needs"])} for i in initiative()["items"] if i["id"] in (TASK, "t3-cutover")]
    for item in items:
        store_queue.upsert(store.conn, {
            "initiative": "demo-initiative", "task_id": item["id"], "kind": "task", "phase": item["phase"],
            "state": item["state"], "needs": item["needs"], "title": item["title"], "surfaces": [], "body": item["body"],
            "extra": {},
        })
    ctx = epic.Ctx(
        repo=tmp_path, cartridge={}, runner=None, specs={}, run_id="epic-settle", date="2026-12-04", max_parallel=1,
        ledger_path=tmp_path / "ledger", provider_profile="p", runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt",
        assume=None, fix_attempts=None, initiative_id="demo-initiative", default_ref="main",
        store=store, work_state="store",
    )

    assert drop_task(ctx, items, items[0], reason="verify-1 passed") is None

    rows = {r["task_id"]: r for r in store_queue.read(store.conn, "demo-initiative")}
    assert rows[TASK]["state"] == "dropped"
    assert rows[TASK]["extra"]["settled_reason"] == "verify-1 passed"
    assert rows["t3-cutover"]["needs"] == []

    # The row's state changed underneath the item, which still says "ready": the drop is refused and the needs return.
    again = [{**i, "state": "ready", "needs": list(i["needs"])} for i in initiative()["items"] if i["id"] in (TASK, "t3-cutover")]
    store_queue.upsert(store.conn, {
        "initiative": "demo-initiative", "task_id": TASK, "kind": "task", "phase": again[0]["phase"], "state": "approved",
        "needs": [], "title": again[0]["title"], "surfaces": [], "body": again[0]["body"], "extra": {},
    })
    store_queue.upsert(store.conn, {
        "initiative": "demo-initiative", "task_id": "t3-cutover", "kind": "task", "phase": again[1]["phase"],
        "state": again[1]["state"], "needs": [TASK], "title": again[1]["title"], "surfaces": [], "body": again[1]["body"],
        "extra": {},
    })

    assert drop_task(ctx, again, again[0], reason="verify-1 passed") is not None

    rows = {r["task_id"]: r for r in store_queue.read(store.conn, "demo-initiative")}
    assert rows[TASK]["state"] == "approved"
    assert "settled_reason" not in (rows[TASK].get("extra") or {})
    assert rows["t3-cutover"]["needs"] == [TASK]


def test_drop_task_with_a_reason_and_no_store_drops_the_file_and_the_item_and_logs_the_reason(tmp_path, caplog) -> None:
    path = tmp_path / f"{TASK}.md"
    path.write_text(f"---\nid: {TASK}\nstate: ready\nneeds: []\n---\n\nbody\n", encoding="utf-8")
    items = [{"id": TASK, "phase": "p1-foundations", "state": "ready", "needs": [], "path": str(path)}]
    ctx = epic.Ctx(
        repo=tmp_path, cartridge={}, runner=None, specs={}, run_id="epic-settle", date="2026-12-04", max_parallel=1,
        ledger_path=tmp_path / "ledger", provider_profile="p", runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt",
        assume=None, fix_attempts=None, initiative_id="demo-initiative", default_ref="main",
        store=None, work_state="files",
    )

    with caplog.at_level(logging.WARNING, logger="harness.epic"):
        assert drop_task(ctx, items, items[0], reason="verify-1 passed") is None

    assert items[0]["state"] == "dropped"
    assert "state: dropped" in path.read_text(encoding="utf-8")
    assert f"settled_reason of {TASK} not stored" in caplog.text
    assert "reason: verify-1 passed" in caplog.text
