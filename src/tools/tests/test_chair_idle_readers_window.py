"""The idle readers' own reads, when the tick hands them no shared rows, take the actions window: no whole-table load."""
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_tools.chair_read_idle_backlog import read_idle_backlog
from agent_tools.chair_read_idle_open import read_idle_open
from agent_tools.chair_read_stale import read_chair_actions, read_stale_candidates
from tests.chair_actions_store import chair_actions_store

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
OLD = (NOW - timedelta(days=30)).isoformat()
OLDER = (NOW - timedelta(days=31)).isoformat()  # the kept row is the older one, so the newer unkept row would win a tie
RECENT = (NOW - timedelta(hours=1)).isoformat()


def _store(ws: Path, rows: list[tuple[str, str, str, dict]]) -> None:
    """`rows` of (ts, kind, status, action_json keys) in the shared store under `ws`/runs."""
    chair_actions_store(ws / "runs", [{"ts": ts, "kind": kind, "status": status, **doc} for ts, kind, status, doc in rows])


def _open_on_the_courier(ws: Path, signature: str) -> None:
    entry = {"ref": f"coxswain://needs_chair/{signature}", "from": "chair", "to": "chair", "note": "n", "id": "m1", "ack": False}
    (ws / "courier.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")


def _old_unkept_and_kept(ws: Path) -> None:
    _store(ws, [
        (OLDER, "needs_chair", "recorded", {"cause": "idle_stall", "signature": "blocked:a", "reason": "old, kept"}),
        (OLD, "needs_chair", "recorded", {"cause": "stalled", "signature": "blocked:a", "reason": "old, not kept"}),
    ])


def test_the_open_reader_reads_an_old_kept_idle_stall_row(tmp_path):
    _old_unkept_and_kept(tmp_path)
    _open_on_the_courier(tmp_path, "blocked:a")
    assert read_idle_open(tmp_path, now=NOW) == ("blocked:a", "old, kept")


def test_the_window_read_drops_an_old_row_of_an_unkept_cause(tmp_path):
    _old_unkept_and_kept(tmp_path)
    rows = read_chair_actions(tmp_path / "runs", NOW)
    assert [json.loads(str(r["action_json"]))["reason"] for r in rows] == ["old, kept"]


def test_the_open_reader_with_neither_rows_nor_a_clock_reads_nothing(tmp_path):
    _store(tmp_path, [(RECENT, "needs_chair", "recorded", {"cause": "idle_stall", "signature": "blocked:a", "reason": "r"})])
    _open_on_the_courier(tmp_path, "blocked:a")
    assert read_idle_open(tmp_path) == (None, None)


def test_the_backlog_reader_counts_no_land_older_than_the_window(tmp_path):
    _store(tmp_path, [(OLD, "land", "done", {"initiative": "a"})])
    assert read_idle_backlog(tmp_path, "files", 4, NOW)["last_progress_at"] is None


def test_the_backlog_reader_counts_a_land_inside_the_window(tmp_path):
    _store(tmp_path, [(OLD, "land", "done", {"initiative": "a"}), (RECENT, "land", "done", {"initiative": "a"})])
    assert read_idle_backlog(tmp_path, "files", 4, NOW)["last_progress_at"] == "2026-12-15T11:00:00Z"


def _task_file(ws: Path) -> None:
    path = ws / "work" / "ship" / "p1" / "t1.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nid: t1\ntitle: T1\nstate: ready\nneeds: []\n---\nbody\n", encoding="utf-8")


def _targeted(ws: Path, rows: list[tuple[str, dict]]) -> None:
    """Needs_chair rows of (ts, action_json keys) aimed at task t1, in the shared store under `ws`/runs."""
    chair_actions_store(ws / "runs", [
        {"ts": ts, "kind": "needs_chair", "target": "t1", "status": "recorded", "initiative": "ship", "task": "t1", **doc}
        for ts, doc in rows
    ])


def test_the_stale_reader_counts_only_the_windowed_row_when_handed_no_actions(tmp_path):
    _task_file(tmp_path)
    _targeted(tmp_path, [(OLD, {"cause": "stalled"}), (RECENT, {"cause": "stalled"})])
    [candidate] = read_stale_candidates(tmp_path, NOW)
    assert candidate["last_chair_action"] == RECENT


def test_the_stale_reader_does_not_read_an_old_unkept_row_when_handed_no_actions(tmp_path):
    _task_file(tmp_path)
    _targeted(tmp_path, [(OLD, {"cause": "stalled"})])
    [candidate] = read_stale_candidates(tmp_path, NOW)
    assert candidate["last_chair_action"] is None
