"""`cox worker hosts`: the pure status line and the run names behind it, on literals."""

from __future__ import annotations

from agent_tools import run_store, worker_restart

LANE = run_store.Lane
NOW, LATER = "2026-12-06T00:00:00Z", "2026-12-06T01:00:00Z"


def test_an_active_host_reads_active() -> None:
    assert worker_restart.status_line({"name": "host-a", "state": "active"}, []) == "host-a  active"


def test_a_draining_host_with_two_claims_shows_the_count_and_the_runs_that_hold_them() -> None:
    line = worker_restart.status_line({"name": "host-a", "state": "draining"}, ["ship-1", "ship-2"])
    assert line == "host-a  draining  2 claims: ship-1, ship-2"


def test_a_draining_host_with_one_claim_reads_singular() -> None:
    assert worker_restart.status_line({"name": "host-a", "state": "draining"}, ["ship-1"]) == "host-a  draining  1 claim: ship-1"


def test_a_draining_host_with_a_phase_not_launched_yet_names_no_run() -> None:
    assert worker_restart.status_line({"name": "host-a", "state": "draining"}, [""]) == "host-a  draining  1 claim: not launched yet"


def test_a_draining_host_with_no_claims_reads_drained() -> None:
    assert worker_restart.status_line({"name": "host-a", "state": "draining"}, []) == "host-a  drained"


def test_any_other_state_shows_the_row_s_own_state_whatever_it_holds() -> None:
    assert worker_restart.status_line({"name": "host-b", "state": "deploy_only"}, []) == "host-b  deploy_only"
    assert worker_restart.status_line({"name": "host-b", "state": "deploy_only"}, ["r1"]) == "host-b  deploy_only"


def test_claim_runs_names_the_lanes_and_unlaunched_phases_of_one_host_only() -> None:
    hosts = [{"name": "host-a"}, {"name": "host-b"}]
    lanes = [LANE("r1", "host-a", "t", "t"), LANE("r2", "host-b", "t", "t")]
    phases = [{"state": "claimed", "claimed_by": "host-a", "lease_until": LATER, "run_id": "r3"}]
    reading = worker_restart.Reading(hosts, lanes, phases, NOW)
    assert worker_restart.claim_runs("host-a", "host-b", reading) == ["r1", "r3"]
    assert worker_restart.claim_runs("host-b", "host-b", reading) == ["r2"]
    assert worker_restart.claim_runs("host-c", "host-b", reading) is None
