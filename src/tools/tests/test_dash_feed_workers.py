"""The dash feed's `workers` key: stored worker rows read as up, stale or gone, absent when the store cannot be read."""

import json
from pathlib import Path

from agent_tools.dash_feed_build import _workers_edge, _workers_v1
from agent_tools.dash_feed_sections import snapshot

_FIXTURE = Path(__file__).parent / "fixtures" / "worker_standing_v1.json"


def _snapshot(**more) -> dict:
    return snapshot("2026-12-01T12:00:00Z", {}, {}, [], [], [], 0, [], 0, [], **more)


def test_the_stored_rows_the_fixture_implies_emit_the_fixtures_workers_exactly():
    fixture = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    stored = [
        {"name": w["name"], "state": "up", "lanes": w["lanes"], "beat_at": w["beat_at"], "machine_id": w["machine_id"]}
        for w in fixture["workers"]
    ]
    assert _workers_v1(stored, fixture["at"]) == fixture["workers"]


def test_a_row_with_an_unreadable_beat_is_gone_with_no_age():
    row = {"name": "worker-a", "state": "up", "lanes": 2, "beat_at": "", "machine_id": "host-a"}
    (out,) = _workers_v1([row], "2026-12-01T12:00:00Z")
    assert (out["state"], out["counted_lanes"], out["beat_age_s"]) == ("gone", 0, None)


def test_the_key_is_absent_when_not_given_and_kept_when_given_even_empty():
    assert "workers" not in _snapshot()
    assert _snapshot(workers=[])["workers"] == []
    assert _snapshot(workers=[{"name": "worker-a"}])["workers"] == [{"name": "worker-a"}]


def test_a_runs_dir_with_no_readable_store_leaves_the_key_absent(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    workers = _workers_edge(runs)
    assert workers is None
    assert "workers" not in _snapshot(workers=workers)
