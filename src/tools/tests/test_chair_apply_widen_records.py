from pathlib import Path

from agent_tools import chair_apply_widen
from agent_tools.queue_export import blob_hash, held_files, plan_export, read_baseline_record
from agent_tools.queue_rows import parse_item

REL = "work/i/p1/t1.md"
TICKET = "---\nstate: ready\ntitle: T\nsurfaces:\n- a.py\nid: t1\nphase: p1\n---\n\nBody.\n"
ACTION = {"kind": "widen_ticket", "initiative": "i", "task_id": "t1", "paths": ["b.py"], "additions": ["the helper"]}


class FakeStore:
    """One task row; `upserts` is every row written to it, a non-empty `refuses` turns each write away."""

    def __init__(self, refuses: str = "") -> None:
        self.row = parse_item("task", ("i", "p1", "t1.md"), TICKET)
        self.before = dict(self.row)
        self.refuses = refuses
        self.upserts: list = []

    def read_queue(self, runs_dir, initiative=None, kind=None):
        return [dict(self.row)]

    def upsert_row_detail(self, runs_dir, row) -> str:
        self.upserts.append(row)
        if self.refuses:
            return self.refuses
        self.row = {**self.row, **row}
        return ""


def _setup(tmp_path: Path, monkeypatch, refuses: str = "") -> FakeStore:
    ticket = tmp_path / REL
    ticket.parent.mkdir(parents=True)
    ticket.write_text(TICKET, encoding="utf-8")
    store = FakeStore(refuses)
    monkeypatch.setattr(chair_apply_widen.run_store, "read_queue", store.read_queue)
    monkeypatch.setattr(chair_apply_widen.run_store, "upsert_row_detail", store.upsert_row_detail)
    return store


def _held(tmp_path: Path, store: FakeStore) -> list:
    on_disk = {REL: (tmp_path / REL).read_text(encoding="utf-8")}
    writes, _ = plan_export([store.row], on_disk)
    return held_files(writes, on_disk, {path: {blob} for path, blob in read_baseline_record(tmp_path).items()})


def test_a_widen_with_runs_dir_puts_the_files_surfaces_body_and_hash_in_the_store_and_baseline(tmp_path, monkeypatch) -> None:
    store = _setup(tmp_path, monkeypatch)
    ok, reason = chair_apply_widen.apply_widen(tmp_path, ACTION, "2026-11-11", runs_dir=tmp_path / "runs")
    text = (tmp_path / REL).read_text(encoding="utf-8")
    parsed = parse_item("task", ("i", "p1", "t1.md"), text)
    assert (ok, reason) == (True, "widened t1: b.py")
    assert parsed["surfaces"] == ["a.py", "b.py"]
    assert (store.row["surfaces"], store.row["body"]) == (parsed["surfaces"], parsed["body"])
    assert read_baseline_record(tmp_path) == {REL: blob_hash(text)}
    assert _held(tmp_path, store) == []


def test_a_widen_without_runs_dir_leaves_the_store_and_baseline_alone(tmp_path, monkeypatch) -> None:
    store = _setup(tmp_path, monkeypatch)
    ok, reason = chair_apply_widen.apply_widen(tmp_path, ACTION, "2026-11-11")
    assert (ok, reason) == (True, "widened t1: b.py")
    assert (store.row, store.upserts) == (store.before, [])
    assert read_baseline_record(tmp_path) == {}
    assert [h.path for h in _held(tmp_path, store)] == [REL]


def test_a_store_refusal_is_reported_and_leaves_the_file_unrecorded_so_the_export_holds_it(tmp_path, monkeypatch) -> None:
    store = _setup(tmp_path, monkeypatch, refuses="exit 1")
    ok, reason = chair_apply_widen.apply_widen(tmp_path, ACTION, "2026-11-11", runs_dir=tmp_path / "runs")
    assert ok is True
    assert reason == "widened t1: b.py; the store did not take the widened t1: exit 1"
    assert read_baseline_record(tmp_path) == {}
    assert [h.path for h in _held(tmp_path, store)] == [REL]


def test_perform_widen_ticket_mirrors_surfaces_body_and_ready_state_to_real_store(tmp_path) -> None:
    from agent_tools import run_store
    from agent_tools.chair_exec import Deps, perform
    from harness.store_migrate import open_store

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    ticket = tmp_path / REL
    ticket.parent.mkdir(parents=True)
    blocked_text = "---\nstate: blocked\ntitle: T\nsurfaces:\n- a.py\nid: t1\nphase: p1\n---\n\nBody.\n"
    ticket.write_text(blocked_text, encoding="utf-8")

    conn = open_store(run_store.store_url_for(runs_dir), "2026-11-11T00:00:00Z")
    conn.close()
    assert run_store.upsert_row_detail(runs_dir, parse_item("task", ("i", "p1", "t1.md"), blocked_text)) == ""

    deps = Deps(
        run=lambda argv: (0, ""),
        delete_branches=lambda repo, pattern: ([], ""),
        acquire_lease=lambda holder, host: "",
        record=lambda a: None,
        run_id=lambda a: "r-1",
        repo_for=lambda a: "",
        runs_dir=runs_dir,
        work_dir=tmp_path,
        now=lambda: "2026-11-11T12:00:00Z",
    )
    results = perform([{**ACTION, "epoch": 1}], deps, lambda: 1, False)
    assert (results[0]["status"], results[0]["reason"]) == ("done", "widened t1: b.py")

    rows = run_store.read_queue(runs_dir, "i", kind="task")
    assert len(rows) == 1
    assert rows[0]["state"] == "ready"
    assert rows[0]["surfaces"] == ["a.py", "b.py"]
    assert "the helper" in rows[0]["body"]
    assert read_baseline_record(tmp_path) == {REL: blob_hash(ticket.read_text(encoding="utf-8"))}
