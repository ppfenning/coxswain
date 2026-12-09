"""`cox worker status`: the pure host status line, the run names behind it, and the host lines built from them, on literals."""

from __future__ import annotations

from agent_tools import run_store, worker_cli, worker_restart

LANE = run_store.Lane
NOW, LATER = "2026-12-06T00:00:00Z", "2026-12-06T01:00:00Z"


def test_a_draining_host_shows_the_count_and_the_runs_that_hold_them() -> None:
    draining = {"name": "host-a", "state": "draining"}
    assert worker_restart.status_line(draining, ["ship-1"]) == "host-a  draining  1 claim: ship-1"
    assert worker_restart.status_line(draining, ["ship-1", "ship-2"]) == "host-a  draining  2 claims: ship-1, ship-2"


def test_a_draining_host_with_a_phase_not_launched_yet_names_no_run() -> None:
    assert worker_restart.status_line({"name": "host-a", "state": "draining"}, [""]) == "host-a  draining  1 claim: not launched yet"


def test_a_draining_host_with_no_claims_reads_drained() -> None:
    assert worker_restart.status_line({"name": "host-a", "state": "draining"}, []) == "host-a  drained"


def test_any_other_state_shows_the_row_s_own_state_whatever_it_holds() -> None:
    assert worker_restart.status_line({"name": "host-b", "state": "deploy_only"}, ["r1"]) == "host-b  deploy_only"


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


def test_host_lines_and_rows_show_each_host_and_nothing_when_the_store_was_unreadable() -> None:
    assert worker_cli.host_lines(_reading(), "host-b") == ["host-a  draining  2 claims: r1, r3", "host-b  active"]
    assert worker_cli.host_rows(_reading(), "host-b") == [
        {"name": "host-a", "state": "draining", "claims": ["r1", "r3"]},
        {"name": "host-b", "state": "active", "claims": ["r2"]},
    ]
    assert worker_cli.host_lines(None, "host-b") == []
    assert worker_cli.host_rows(None, "host-b") == []
