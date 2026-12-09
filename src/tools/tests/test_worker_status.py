"""`cox worker status`: the worker lines of a draining worker and the run names behind them, on literals."""

from __future__ import annotations

from agent_tools import worker_cli

NOW = "2026-12-06T00:00:00Z"


def _worker_line(draining: dict[str, list[str] | None]) -> str:
    workers = [{"name": "host-a", "state": "up", "lanes": 2, "capabilities_json": [], "beat_at": NOW}]
    return worker_cli.status_lines([], workers, NOW, draining)[-1]


def test_a_draining_worker_with_a_phase_not_launched_yet_names_no_run() -> None:
    assert _worker_line({"host-a": [""]}).startswith("worker host-a: draining, 1 claim(s) left: not launched yet, [], beat")


def test_a_draining_worker_with_no_claims_reads_drained() -> None:
    assert _worker_line({"host-a": []}).startswith("worker host-a: drained, [], beat")
