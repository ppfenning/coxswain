from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from agent_tools import chair_exec, courier
from agent_tools.chair_exec import Deps, perform
from harness.store_dialect import StoreDeadline


def _deps(tmp_path: Path, **over) -> Deps:
    kwargs = {
        "run": lambda argv: (0, ""),
        "delete_branches": lambda repo, pattern: ([], ""),
        "acquire_lease": lambda holder, host: "",
        "record": lambda a: None,
        "run_id": lambda a: "r-1",
        "repo_for": lambda a: "/r",
        "work_dir": tmp_path,
        "runs_dir": tmp_path / "runs",
        **over,
    }
    return Deps(**kwargs)


@pytest.mark.parametrize(
    "exc",
    [
        sqlite3.OperationalError("connection lost"),
        StoreDeadline("deadline expired"),
        RuntimeError("psycopg error"),
        OSError("disk error"),
    ],
)
def test_ack_done_land_notices_store_errors_do_not_abort_perform_or_lands_collect(tmp_path: Path, monkeypatch, exc) -> None:
    (tmp_path / "work" / "i" / "p1").mkdir(parents=True)
    (tmp_path / "work" / "i" / "p1" / "t1.md").write_text("---\nid: t1\nstate: done\n---\n", encoding="utf-8")
    msg = courier.send(
        courier.Reference("task", "t1"), "chair", "op", "landed", "msg-1", event="needs_attention", fields={"task_id": "t1"}
    )
    (tmp_path / "courier.jsonl").write_text(f"{json.dumps(msg)}\n", encoding="utf-8")

    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(courier, "ack_file", boom)

    collected = []

    class FakeLands:
        def collect(self):
            collected.append("collected")
            return []

    recorded: list = []
    results = perform(
        [{"kind": "standby", "epoch": 1}],
        _deps(tmp_path, lands=FakeLands(), record=recorded.append),
        lambda: 1,
        False,
    )
    assert collected == ["collected"]
    assert [(r["action"]["kind"], r["status"]) for r in results] == [("standby", "recorded")]


@pytest.mark.parametrize(
    "action",
    [
        {"kind": "announce_hold", "initiative": "i", "task_id": "t1", "key": "k1", "reason": "needs you: x", "epoch": 1},
        {"kind": "hold_initiative", "initiative": "i", "reason": "needs you: x", "key": "k2", "epoch": 1},
        {"kind": "stall_alarm", "stall": "no_land:i", "since": "2026-12-01T00:00:00Z", "subject": "i", "detail": "d", "epoch": 1},
    ],
)
def test_best_effort_courier_notice_sites_return_failed_instead_of_crashing(tmp_path: Path, monkeypatch, action) -> None:
    def boom(*a, **k):
        raise StoreDeadline("store timeout")

    monkeypatch.setattr(courier, "append_file", boom)
    monkeypatch.setattr(chair_exec.run_store, "upsert_row_detail", lambda *a, **k: "")
    deps = _deps(
        tmp_path,
        initiative_rows=lambda: [{"kind": "initiative", "initiative": "i", "state": "ready", "extra": {}}],
    )
    results = perform([action], deps, lambda: 1, False)
    assert len(results) == 1
    assert results[0]["status"] == "failed"


def test_ack_run_exited_store_errors_do_not_break_fetch_exit(tmp_path: Path, monkeypatch) -> None:
    entry = courier.send(courier.Reference("run", "i-1"), "lane", "chair", "exited", "exit-1", event="run_exited", fields={"run": "i-1"})
    (tmp_path / "courier.jsonl").write_text(f"{json.dumps(entry)}\n", encoding="utf-8")
    (tmp_path / "runs").mkdir()

    def boom(*a, **k):
        raise sqlite3.OperationalError("bus write failed")

    monkeypatch.setattr(courier, "ack_file", boom)
    monkeypatch.setattr(chair_exec.chair_apply_fetch, "apply_fetched_approvals", lambda *a: ([], []))
    action = {"kind": "fetch_exit", "run": "i-1", "initiative": "i", "epoch": 1}
    results = perform([action], _deps(tmp_path), lambda: 1, False)
    assert results[0]["status"] == "done"
