"""`cox worker status`: the worker lines of a draining worker and the run names behind them, on literals."""

from __future__ import annotations

from agent_tools import run_store, worker_cli, worker_restart

LANE = run_store.Lane
NOW, LATER = "2026-12-06T00:00:00Z", "2026-12-06T01:00:00Z"


def _worker_line(draining: dict[str, list[str] | None]) -> str:
    workers = [{"name": "host-a", "state": "up", "lanes": 2, "capabilities_json": [], "beat_at": NOW}]
    return worker_cli.status_lines([], workers, NOW, draining)[-1]


def test_a_draining_worker_shows_the_count_and_the_runs_that_hold_them() -> None:
    assert _worker_line({"host-a": ["ship-1", "ship-2"]}).startswith("worker host-a: draining, 2 claim(s) left: ship-1, ship-2, [], beat")


def test_a_draining_worker_with_a_phase_not_launched_yet_names_no_run() -> None:
    assert _worker_line({"host-a": [""]}).startswith("worker host-a: draining, 1 claim(s) left: not launched yet, [], beat")


def test_a_draining_worker_with_no_claims_reads_drained() -> None:
    assert _worker_line({"host-a": []}).startswith("worker host-a: drained, [], beat")


def _reading() -> worker_restart.Reading:
    hosts = [{"name": "host-a", "state": "draining"}, {"name": "host-b", "state": "active"}]
    lanes = [LANE("r1", "host-a", "t", "t"), LANE("r2", "host-b", "t", "t")]
    phases = [{"state": "claimed", "claimed_by": "host-a", "lease_until": LATER, "run_id": "r3"}]
    return worker_restart.Reading(hosts, lanes, phases, NOW)


def test_claim_runs_names_the_lanes_and_unlaunched_phases_of_one_host_only() -> None:
    reading = _reading()
    assert worker_restart.claim_runs("host-a", "host-b", reading) == ["r1", "r3"]
    assert worker_restart.claim_runs("host-b", "host-b", reading) == ["r2"]
    assert worker_restart.claim_runs("host-c", "host-b", reading) is None
