"""The phase worker's pure rules: lanes, capabilities, repository tokens, the launch, and `cox worker status` lines.
The loop itself is glue, proven against a real store by smoke/test_worker_claims.py."""

import pytest

from agent_tools import machine_refusal, run_store, worker, worker_cli, worker_ports, worker_restart
from harness import phase_pick

NOW = "2026-11-20T10:00:00Z"


def _lane_rows(ok: bool) -> list[dict]:
    from agent_tools import lane_prereqs

    checks = [lane_prereqs.DOCKER_CHECK, *lane_prereqs.CLIENT_TOOLS, *(lane_prereqs.image_check(i) for i in lane_prereqs.SMOKE_IMAGES)]
    return [{"check": c, "ok": ok if c == lane_prereqs.DOCKER_CHECK else True, "detail": ""} for c in checks]


def test_free_lanes_share_the_machine_with_old_model_runs():
    assert worker.free_lanes(3, 1, 1) == 1
    assert worker.free_lanes(1, 1, 0) == 0
    assert worker.free_lanes(1, 0, 4) == 0


def test_old_model_runs_are_the_live_runs_no_claim_started():
    assert worker.old_model_runs(["ship.p1-1", "old-3", "other-1"], {"ship.p1-1", ""}) == 2


def test_docker_is_advertised_only_when_the_lane_checks_pass_whatever_was_declared():
    assert worker.capabilities(["os:linux"], ["docker"], _lane_rows(True)) == ["docker", "os:linux"]
    assert worker.capabilities(["os:linux"], ["docker"], _lane_rows(False)) == ["os:linux"]
    assert worker.capabilities(["os:linux"], [], []) == ["os:linux"]


def test_a_declared_key_replaces_the_detected_one():
    assert worker.capabilities(["os:linux", "arch:amd64"], ["os:macos", "toolchain:go"], []) == [
        "arch:amd64", "os:macos", "toolchain:go",
    ]


def test_repo_tokens_name_only_the_queued_repos_checked_out_here():
    assert worker.repo_tokens(["~/src/app", "~/src/lib/", "", "~/src/gone"], {"~/src/app", "~/src/lib/"}) == ["repo:app", "repo:lib"]


def test_the_launch_is_the_phase_lane_of_the_claim_under_the_loop_s_label():
    assert worker.launch_argv("ship", "p1", "ship.p1-1", "chair-x", "w1", 4) == [
        "cox", "route", "launch", "epic", "--local", "--initiative", "work/ship", "--phase", "p1", "--run-id", "ship.p1-1",
        "--label", "chair-x", "--no-claim", "--lane-worker", "w1", "--claim-epoch", "4",
    ]
    assert worker.launch_label({"session": "chair-x"}, "worker:w1") == "chair-x"
    assert worker.launch_label(None, "worker:w1") == "worker:w1"
    assert worker.launch_label({"session": ""}, "worker:w1") == "worker:w1"


def test_status_says_who_holds_a_claim_and_when_one_has_lapsed():
    phases = [
        {"initiative": "ship", "phase": "p1", "state": "claimed", "claim_epoch": 2, "attempts": 2, "claimed_by": "w1",
         "lease_until": "2026-11-20T10:00:30Z", "requires_json": ["docker"], "run_id": "ship.p1-2"},
        {"initiative": "ship", "phase": "p2", "state": "claimed", "claim_epoch": 1, "attempts": 1, "claimed_by": "w2",
         "lease_until": "2026-11-20T09:59:00Z", "requires_json": [], "run_id": ""},
        {"initiative": "ship", "phase": "p3", "state": "ready", "claim_epoch": 0, "attempts": 1, "ready_at": "2026-11-20T10:01:00Z",
         "requires_json": ["os:macos"]},
    ]
    workers = [{"name": "w1", "state": "up", "lanes": 1, "capabilities_json": ["docker"], "beat_at": NOW}]
    assert worker_cli.status_lines(phases, workers, NOW) == [
        "ship/p1: claimed, epoch 2, 2 attempt(s), needs [docker]; held by w1 until 2026-11-20T10:00:30Z; run ship.p1-2",
        "ship/p2: claimed, epoch 1, 1 attempt(s), needs []; lapsed at 2026-11-20T09:59:00Z, 60s ago (was w2's, epoch 1), "
        "claimable",
        "ship/p3: ready, epoch 0, 1 attempt(s), needs [os:macos]; claimable from 2026-11-20T10:01:00Z",
        "",
        f"worker w1: up, 1 lane(s), [docker], beat {NOW} (0s ago)",
    ]
    assert worker_cli.status_lines([], [], NOW) == ["the phase queue is empty", "", "no worker has registered"]


def test_status_shows_a_draining_worker_with_the_live_lanes_left_on_its_host():
    workers = [
        {"name": "host-a", "state": "up", "lanes": 2, "capabilities_json": [], "beat_at": NOW},
        {"name": "host-b", "state": "up", "lanes": 2, "capabilities_json": [], "beat_at": NOW},
    ]
    hosts = [{"name": "host-a", "state": "draining"}, {"name": "host-b", "state": "active"}]
    lanes = [run_store.Lane("r1", "host-a", "t", "t"), run_store.Lane("r2", "host-a", "t", "t"), run_store.Lane("r3", "host-b", "t", "t")]
    draining = worker_cli.draining_claims(workers, worker_restart.Reading(hosts, lanes, [], NOW), "host-c", "m-local")
    assert draining == {"host-a": ["r1", "r2"]}
    assert worker_cli.draining_claims(workers, None, "host-c", "m-local") == {}
    assert worker_cli.status_lines([], workers, NOW, {"host-a": None})[-2].startswith("worker host-a: draining, claims unknown,")
    assert worker_cli.status_lines([], workers, NOW, draining)[-2:] == [
        f"worker host-a: draining, 2 claim(s) left: r1, r2, [], beat {NOW} (0s ago)",
        f"worker host-b: up, 2 lane(s), [], beat {NOW} (0s ago)",
    ]


def test_status_reads_the_claims_only_when_a_worker_s_own_hosts_row_is_draining():
    workers = [{"name": "host-a"}, {"name": "host-b"}]
    assert worker_cli.any_draining(workers, [{"name": "host-a", "state": "active"}, {"name": "host-b", "state": "active"}]) is False
    assert worker_cli.any_draining(workers, [{"name": "host-a", "state": "active"}, {"name": "host-b", "state": "draining"}]) is True
    assert worker_cli.any_draining(workers, [{"name": "pi", "state": "draining"}]) is False  # a drained host with no worker
    assert worker_cli.any_draining([], []) is False


def test_status_shows_a_worker_started_with_a_name_as_draining_only_when_its_own_hosts_row_drains():
    workers = [{"name": "custom", "state": "up", "lanes": 1, "capabilities_json": [], "beat_at": NOW, "machine_id": "m-local"}]
    phases = [{"state": "claimed", "claimed_by": "custom", "lease_until": "2026-12-06T01:00:00Z", "run_id": ""}]
    own = worker_restart.Reading([{"name": "custom", "state": "draining"}, {"name": "host-c", "state": "active"}], [], phases, NOW)
    other = worker_restart.Reading([{"name": "custom", "state": "active"}, {"name": "host-c", "state": "draining"}], [], phases, NOW)
    assert worker_cli.draining_claims(workers, own, "host-c", "m-local") == {"custom": [""]}
    assert worker_cli.draining_claims(workers, other, "host-c", "m-local") == {}
    assert worker_cli.status_lines([], workers, NOW, {"custom": [""]})[-1].startswith(
        "worker custom: draining, 1 claim(s) left: not launched yet,")


def test_a_draining_worker_with_no_claims_left_reads_drained():
    workers = [{"name": "host-a", "state": "up", "lanes": 2, "capabilities_json": [], "beat_at": NOW}]
    assert worker_cli.status_lines([], workers, NOW, {"host-a": []})[-1].startswith("worker host-a: drained, [], beat")


def test_status_shows_the_cartridge_snapshot_each_worker_s_own_last_launch_built_with():
    workers = [
        {"name": "w1", "state": "up", "lanes": 1, "capabilities_json": [], "beat_at": NOW, "cartridge_sha": "abc123" * 8},
        {"name": "w2", "state": "up", "lanes": 1, "capabilities_json": [], "beat_at": NOW, "cartridge_sha": "def456" * 8},
        {"name": "w3", "state": "up", "lanes": 1, "capabilities_json": [], "beat_at": NOW, "cartridge_sha": ""},
    ]
    assert worker_cli.status_lines([], workers, NOW)[-3:] == [
        f"worker w1: up, 1 lane(s), [], beat {NOW} (0s ago), cartridges abc123abc123",
        f"worker w2: up, 1 lane(s), [], beat {NOW} (0s ago), cartridges def456def456",
        f"worker w3: up, 1 lane(s), [], beat {NOW} (0s ago)",
    ]


def test_status_reads_a_worker_s_standing_from_its_beat_age_not_its_stored_state():
    stale = {"name": "host-b", "state": "up", "lanes": 1, "capabilities_json": ["docker"], "beat_at": "2026-11-20T09:58:00Z"}
    gone = {"name": "host-a", "state": "up", "lanes": 2, "capabilities_json": ["docker"], "beat_at": "2026-11-17T10:00:00Z",
            "machine_id": "machine-a"}
    unreadable = {"name": "host-c", "state": "up", "lanes": 1, "capabilities_json": [], "beat_at": ""}
    assert worker_cli.status_lines([], [stale, gone, unreadable], NOW)[2:] == [
        "worker host-b: stale, 1 lane(s), [docker], beat 2026-11-20T09:58:00Z (2m00s ago)",
        "worker host-a: gone, 2 lane(s), [docker], beat 2026-11-17T10:00:00Z (3d00h ago), machine machine-a",
        "worker host-c: gone, 1 lane(s), [], beat ",
    ]


def test_the_json_view_of_a_worker_carries_the_same_standing_as_its_text_line():
    gone = {"name": "host-a", "state": "up", "lanes": 2, "capabilities_json": [], "beat_at": "2026-11-17T10:00:00Z"}
    up = {"name": "host-b", "state": "up", "lanes": 3, "capabilities_json": [], "beat_at": NOW}
    assert [(v["state"], v["beat_age_s"], v["counted_lanes"]) for v in (worker_cli.worker_view(w, NOW) for w in (gone, up))] == [
        ("gone", 259200, 0), ("up", 0, 3)]


def test_status_shows_a_lapsed_claim_s_lost_run_and_whether_the_chair_marked_it():
    row = {"initiative": "ship", "phase": "p1", "state": "claimed", "claim_epoch": 1, "attempts": 1, "claimed_by": "a",
           "lease_until": "2026-11-20T09:59:28Z", "heartbeat_at": "2026-11-20T09:58:56Z", "requires_json": [],
           "run_id": "ship.p1-1", "reason": ""}
    assert worker_cli.claim_of(row, NOW) == {"holder": "a", "epoch": 1, "lease_until": "2026-11-20T09:59:28Z",
                                             "run_id": "ship.p1-1", "lapsed": True, "lapsed_s": 32, "marked_lost": False}
    (line, *_) = worker_cli.status_lines([row], [], NOW)
    assert line == ("ship/p1: claimed, epoch 1, 1 attempt(s), needs []; lapsed at 2026-11-20T09:59:28Z, 32s ago "
                    "(was a's, epoch 1); run ship.p1-1 lost, claimable")
    marked = {**row, "reason": phase_pick.lost_reason(row)}
    assert worker_cli.claim_of(marked, NOW)["marked_lost"] is True
    assert worker_cli.status_lines([marked], [], NOW)[0].endswith("; run ship.p1-1 lost (the chair marked it), claimable")
    held = {**row, "lease_until": "2026-11-20T10:00:20Z"}
    assert worker_cli.claim_of(held, NOW) == {**worker_cli.claim_of(row, NOW), "lease_until": "2026-11-20T10:00:20Z",
                                              "lapsed": False, "lapsed_s": None}
    assert worker_cli.claim_of({**row, "state": "ready"}, NOW) is None


def test_a_worker_s_store_url_bounds_every_call_inside_the_heartbeat_window():
    bounded = worker.bounded_url("postgresql://u:p@db:5432/cox?options=-csearch_path%3Ds")
    assert "connect_timeout=5" in bounded
    assert "options=-csearch_path%3Ds+-c+statement_timeout%3D5000+-c+lock_timeout%3D3000" in bounded, bounded
    assert "connect_timeout=2" in worker.bounded_url("postgresql://db/cox?connect_timeout=2")
    assert worker.bounded_url("sqlite:///x.db") == "sqlite:///x.db"


def test_a_gate_s_refusal_is_told_apart_from_a_failed_launch():
    assert worker.refused(2, "routing: ship.p1-1 is already running (pid 9) on host-a\n")
    assert worker.refused(2, "refusing: the landing loop is held by chair-x (live); pass --force to override")
    assert worker.refused(2, "routing: usage stop: weekly ceiling")
    assert not worker.refused(2, "routing: ship has no phase p9; phases: p1")
    assert not worker.refused(1, "routing: launch failed: is already running")


NETWORK_EXIT = ("routing: git fetch origin in the coxswain checkout exited 128: "
                "fatal: unable to access the forge: Could not resolve host\n")


def test_a_launch_that_exits_on_a_network_error_is_a_refunded_retry_that_sets_no_repository_aside():
    found, refusal = worker.launch_verdict(2, NETWORK_EXIT, 2)
    gate, _ = worker.launch_verdict(2, "routing: usage stop: weekly ceiling", 2)
    assert refusal is None
    assert found.kind == "retry" and found.refund is True, found
    assert found.reason == f"the launch hit a network error: {NETWORK_EXIT.strip()} [machine refusals refunded: 1]", found
    assert (found.kind, found.refund, found.wait_s) == (gate.kind, gate.refund, gate.wait_s), (found, gate)


REF_LOCK_EXIT = "routing: git fetch origin in the checkout exited 1: error: cannot lock ref refs/remotes/origin/main\n"


def test_a_launch_that_exits_on_a_ref_lock_is_a_refunded_retry_that_sets_no_repository_aside():
    found, refusal = worker.launch_verdict(2, REF_LOCK_EXIT, 2)
    gate, _ = worker.launch_verdict(2, "routing: usage stop: weekly ceiling", 2)
    assert refusal is None
    assert found.kind == "retry" and found.refund is True, found
    assert found.reason == f"the launch hit a ref-lock fault: {REF_LOCK_EXIT.strip()} [machine refusals refunded: 1]", found
    assert (found.kind, found.refund, found.wait_s) == (gate.kind, gate.refund, gate.wait_s), (found, gate)


def test_a_fetch_that_failed_on_the_network_keeps_the_network_reason_and_any_other_exit_still_counts():
    down, _ = worker.launch_verdict(2, NETWORK_EXIT, 2)
    other, _ = worker.launch_verdict(2, "routing: git fetch origin in the checkout exited 1: fatal: bad object", 2)
    assert down.reason.startswith("the launch hit a network error:"), down
    assert (other.kind, other.refund) == ("retry", False), other


QUIET = "the phase smoke failed: check 'smoke' failed: exit 1"  # no marker on its last line; its tails reported the outage


def _smoke_facts(smoke: phase_pick.SmokeSeen) -> worker.LaneFacts:
    return worker.LaneFacts(("t1",), ("t1",), None, smoke)


def test_a_failed_smoke_that_hit_a_network_error_is_a_refunded_retry_and_any_other_is_still_failed():
    down = "the phase smoke failed: fatal: unable to access the forge: Could not resolve host: forge.example"
    named = "the phase smoke failed: FAILED t::x - AssertionError: connection refused"
    found = worker.lane_verdict(_claim_attempts(phase_pick.MAX_ATTEMPTS),
                                _smoke_facts(phase_pick.SmokeSeen(False, down, network=True)))
    quiet = worker.lane_verdict(_claim(), _smoke_facts(phase_pick.SmokeSeen(False, QUIET, network=True)))
    other = worker.lane_verdict(_claim(), _smoke_facts(phase_pick.SmokeSeen(False, "the phase smoke failed: wiring")))
    unflagged = worker.lane_verdict(_claim(), _smoke_facts(phase_pick.SmokeSeen(False, QUIET, network=False)))
    test_failure = worker.lane_verdict(_claim(), _smoke_facts(phase_pick.SmokeSeen(False, named, network=False)))
    assert found.kind == "retry" and found.refund is True, found
    assert found.reason == f"the check hit a network error: {down} [machine refusals refunded: 1]", found
    assert (quiet.kind, quiet.refund) == ("retry", True), quiet
    assert quiet.reason == f"the check hit a network error: {QUIET} [machine refusals refunded: 1]", quiet
    for verdict in (other, unflagged, test_failure):
        assert (verdict.kind, verdict.outcome, verdict.refund) == ("quarantine", "failed", False), verdict


SMOKE_DOWN = "the phase smoke failed: fatal: unable to access the forge: Connection refused"


def test_a_network_error_within_the_episodes_cap_is_refunded_and_the_next_counts_its_attempt():
    within = machine_refusal.with_refunds("the launch hit a network error: earlier", machine_refusal.REFUNDS - 1)
    spent = machine_refusal.with_refunds("the launch hit a network error: earlier", machine_refusal.REFUNDS)
    refunded, _ = worker.launch_verdict(2, NETWORK_EXIT, 1, within)
    counted, aside = worker.launch_verdict(2, NETWORK_EXIT, 1, spent)
    assert (refunded.kind, refunded.refund) == ("retry", True), refunded
    assert machine_refusal.refunds_of(refunded.reason) == machine_refusal.REFUNDS, refunded
    assert aside is None
    assert (counted.kind, counted.refund, counted.wait_s) == ("retry", False, phase_pick.backoff_s(1)), counted
    assert "counted, after 3 refunded this episode" in counted.reason, counted
    assert machine_refusal.refunds_of(counted.reason) == machine_refusal.REFUNDS, counted


def test_a_failed_smoke_that_hit_a_network_error_past_the_episodes_cap_counts_its_attempt():
    facts = worker.LaneFacts(("t1",), ("t1",), None, phase_pick.SmokeSeen(False, SMOKE_DOWN, network=True))
    spent = machine_refusal.with_refunds("the check hit a network error: earlier", machine_refusal.REFUNDS)
    from harness.store_phases import Claim

    within = worker.lane_verdict(Claim("ship", "p1", 1, NOW, {"attempts": 1, "reason": ""}), facts)
    counted = worker.lane_verdict(Claim("ship", "p1", 1, NOW, {"attempts": 1, "reason": spent}), facts)
    assert (within.kind, within.refund) == ("retry", True), within
    assert (counted.kind, counted.refund) == ("retry", False), counted
    assert "counted, after 3 refunded this episode" in counted.reason, counted


def _network_rounds(verdict_of) -> list[tuple[str, bool, int]]:
    """Claims of a phase whose every launch or smoke reports a network error, each through the claim (one attempt up),
    the verdict and the release (`store_phases.release`: a refund gives the attempt back): (kind, refund, attempts)."""
    reason, attempts, seen = "", 0, []
    for _ in range(12):
        found = verdict_of(attempts + 1, reason)
        attempts += 0 if found.refund else 1
        seen.append((found.kind, found.refund, attempts))
        if found.kind != "retry":
            break
        reason = found.reason
    return seen


def test_a_launch_that_always_hits_a_network_error_is_refunded_three_times_then_fails_at_max_attempts():
    seen = _network_rounds(lambda attempts, prior: worker.launch_verdict(2, NETWORK_EXIT, attempts, prior)[0])
    assert seen == [("retry", True, 0)] * machine_refusal.REFUNDS + [
        ("retry", False, 1), ("retry", False, 2), ("quarantine", False, phase_pick.MAX_ATTEMPTS)], seen


def test_a_smoke_that_always_hits_a_network_error_is_refunded_three_times_then_fails_at_max_attempts():
    from harness.store_phases import Claim

    facts = worker.LaneFacts(("t1",), ("t1",), None, phase_pick.SmokeSeen(False, SMOKE_DOWN, network=True))
    seen = _network_rounds(lambda attempts, prior: worker.lane_verdict(
        Claim("ship", "p1", 1, NOW, {"attempts": attempts, "reason": prior}), facts))
    assert seen == [("retry", True, 0)] * machine_refusal.REFUNDS + [
        ("retry", False, 1), ("retry", False, 2), ("quarantine", False, phase_pick.MAX_ATTEMPTS)], seen


def test_smoke_of_reads_the_network_fault_key_and_an_older_row_without_it_reads_false():
    why = "the phase smoke failed: check 'smoke' failed: exit 1"
    network = {"run_id": "r1", "ok": 0, "result_json": {"reason": why, "network_fault": True}}
    older = {"run_id": "r1", "ok": 0, "result_json": {"reason": why}}
    assert worker._smoke_of(network, [network]).network is True
    assert worker._smoke_of(older, [older]).network is False
    assert worker._smoke_of({"run_id": "r1", "ok": 0, "result_json": None}, []).network is False


def test_a_launch_that_exits_2_for_another_reason_is_still_a_counted_retry():
    found, refusal = worker.launch_verdict(2, "routing: ship has no phase p9; phases: p1\n", 1)
    assert refusal is None
    assert found.kind == "retry" and found.refund is False, found
    assert found.reason == "the launch exited 2: routing: ship has no phase p9; phases: p1", found


# The heartbeat pass, driven by an injected clock: no sleep, no thread. A store that does not answer is a heartbeat
# that raises, as a bounded statement that timed out does.

def _claim(phase: str = "p1", epoch: int = 1):
    from harness.store_phases import Claim

    return Claim("ship", phase, epoch, "2026-11-20T10:01:00Z", {"attempts": 1})


class _Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _pass(leases, clock, heartbeat):
    """One heartbeat pass; the runs it asked to stop. The request only records, as `stopper`'s returns at once."""
    stopped: list = []
    worker.beat(leases, heartbeat, lambda claim, run: stopped.append(run), clock, lambda line: None)
    return stopped


def _timed_out(claim):
    raise TimeoutError("statement timeout")


def test_a_claim_whose_heartbeats_time_out_is_stopped_early_enough_to_be_gone_by_45_seconds():
    clock, leases = _Clock(), worker.Leases()
    run = worker.Running("ship.p1-1", 4242)
    leases.add(_claim(), clock(), run)  # the clock starts when the worker set out to claim
    for t in (110.0, 120.0):  # each due heartbeat fits before the stop time (137), and times out
        clock.t = t
        assert _pass(leases, clock, _timed_out) == []
    clock.t = 130.0  # due again, but a 10 s call from here could end past 137: stop now instead
    assert _pass(leases, clock, _timed_out) == [run]
    (held,) = leases.snapshot()
    assert (held.state, held.stopped) == ("expired", False)  # stopped is set by the stop thread once the run is gone
    assert leases.take(_claim()) is None  # the main loop writes nothing for it


def test_a_heartbeat_that_runs_long_and_fails_is_stopped_on_its_return():
    clock, leases = _Clock(), worker.Leases()
    run = worker.Running("ship.p1-1", 4242)
    leases.add(_claim(), clock(), run)
    clock.t = 127.0  # due and fits: 127 + 10 = 137

    def slow(claim):
        clock.t = 137.5  # the call took its whole bound, and then some
        raise TimeoutError("statement timeout")

    assert _pass(leases, clock, slow) == [run]


def test_a_worker_on_a_short_lease_beats_and_stops_on_its_own_timings():
    short = phase_pick.Timings.of(48)  # a heartbeat every 8 s, a stop 36 s after the last good one
    clock, leases = _Clock(), worker.Leases(timings=short)
    run = worker.Running("ship.p1-1", 4242)
    leases.add(_claim(), clock(), run)
    assert leases.snapshot()[0].beat_due == 108.0
    beats: list[float] = []
    for t in (107.0, 108.0, 116.0):
        clock.t = t
        assert _pass(leases, clock, lambda claim: beats.append(clock.t) or True) == []
    assert beats == [108.0, 116.0] and leases.snapshot()[0].last_ok == 116.0
    for t in (124.0, 132.0):  # due, and t + 10 still ends before the stop at 116 + 28: sent, and it times out
        clock.t = t
        assert _pass(leases, clock, _timed_out) == []
    clock.t = 140.0
    assert _pass(leases, clock, _timed_out) == [run]  # 140 + 10 > 144: stop, 28 s after the last good heartbeat
    assert leases.snapshot()[0].state == "expired"


@pytest.mark.parametrize("lease_s", [0, 32, 40, 47, 601, 3600])
def test_a_lease_outside_the_floor_and_the_cap_is_refused_with_exit_2_before_the_store_is_opened(
        lease_s, monkeypatch, tmp_path, capsys):
    import argparse

    monkeypatch.setattr(worker_cli, "_workspace", lambda a: tmp_path)
    monkeypatch.setattr(worker_ports, "build", lambda *a, **k: pytest.fail("the store was opened"))
    a = argparse.Namespace(capability=None, lease_s=lease_s, name="w", lanes=None)
    assert worker_cli.cmd_run(a) == 2
    said = capsys.readouterr().out
    assert said.startswith(f"worker: --lease-s {lease_s}: ") and "a lease runs from 48s to 600s" in said, said


def test_the_lease_floor_and_cap_the_help_names_are_the_rules():
    from agent_tools import cli

    (arg,) = [a for a in cli._WORKER_ARGS if a.flags == ("--lease-s",)]
    assert f"from {phase_pick.MIN_LEASE_S} to {phase_pick.MAX_LEASE_S}" in arg.kwargs["help"]


def test_the_worker_bounds_each_statement_past_the_server_s_and_the_heartbeat_s_whole_call():
    assert worker.STATEMENT_S == worker.STATEMENT_TIMEOUT_MS / 1000 + 1 == 6
    assert worker.STATEMENT_S < phase_pick.HEARTBEAT_CALL_S


def test_a_good_heartbeat_moves_the_clock_and_a_refused_one_stops_the_run_at_once():
    clock, leases = _Clock(), worker.Leases()
    run = worker.Running("ship.p1-1", 4242)
    leases.add(_claim(), clock(), run)
    for t in (110.0, 120.0, 130.0, 140.0, 150.0, 160.0):
        clock.t = t
        assert _pass(leases, clock, lambda claim: True) == []
    assert leases.snapshot()[0].last_ok == 160.0
    clock.t = 170.0
    assert _pass(leases, clock, lambda claim: False) == [run]
    assert leases.snapshot()[0].state == "lost"


def test_a_claim_not_yet_due_is_left_alone_and_one_the_main_loop_settled_is_not_stopped():
    clock, leases = _Clock(), worker.Leases()
    leases.add(_claim(), clock())
    calls: list = []
    clock.t = 105.0
    assert _pass(leases, clock, lambda claim: calls.append(claim) or True) == []
    assert calls == []
    assert leases.take(_claim()) is not None  # settled by the main loop while it was still held
    clock.t = 200.0
    assert _pass(leases, clock, _timed_out) == []


def test_a_slow_stop_of_one_lane_never_holds_up_the_other_lane_s_heartbeat():
    """Two lanes: p1's heartbeat is refused and its stop blocks until released; p2 renews on the same pass and on
    the next, while p1's stop is still running on its own thread."""
    import threading

    clock, leases = _Clock(), worker.Leases()
    slow, fast = worker.Running("ship.p1-1", 4241), worker.Running("ship.p2-1", 4242)
    leases.add(_claim("p1"), clock(), slow)
    leases.add(_claim("p2"), clock(), fast)
    release, entered = threading.Event(), threading.Event()

    def stop(run):
        entered.set()
        return release.wait(30)

    request = worker.stopper(stop, leases, lambda line: None)
    renewed: list[str] = []

    def heartbeat(claim):
        renewed.append(claim.phase)
        return claim.phase == "p2"

    clock.t = 110.0
    worker.beat(leases, heartbeat, request, clock, lambda line: None)
    assert entered.wait(5)  # p1's stop is running, and blocked
    clock.t = 120.0
    worker.beat(leases, heartbeat, request, clock, lambda line: None)
    assert renewed == ["p1", "p2", "p2"]
    states = {h.claim.phase: (h.state, h.stopped, h.last_ok) for h in leases.snapshot()}
    assert states == {"p1": ("lost", False, 100.0), "p2": ("held", False, 120.0)}
    release.set()
    for _ in range(100):
        if {h.claim.phase: h.stopped for h in leases.snapshot()}["p1"]:
            break
        threading.Event().wait(0.05)
    assert {h.claim.phase: h.stopped for h in leases.snapshot()} == {"p1": True, "p2": False}


def test_a_lanes_facts_are_the_phases_open_tasks_its_roll_ups_in_any_run_and_its_last_round():
    rows = [{"kind": "task", "task_id": "t2", "phase": "p1", "state": "ready"},
            {"kind": "task", "task_id": "t1", "phase": "p1", "state": "approved"},
            {"kind": "task", "task_id": "t0", "phase": "p1", "state": "dropped"},
            {"kind": "task", "task_id": "t9", "phase": "p2", "state": "ready"},
            {"kind": "initiative", "task_id": "ship", "phase": "", "state": "ready"}]
    rollups = [{"phase": "p1", "task_id": "t1"}, {"phase": "p1", "task_id": "t1"}, {"phase": "p2", "task_id": "t9"}]
    facts = worker.lane_facts(rows, rollups, "p1", (1, "revise"), [], "ship.p1-1")
    assert facts == worker.LaneFacts(("t1", "t2"), ("t1",), (1, "revise"), None)
    quarantined = worker.lane_facts(rows, rollups, "p1", (2, "quarantine"), [], "ship.p1-1", "goal missed")
    assert (quarantined.last_round, quarantined.reason) == ((2, "quarantine"), "goal missed")


def test_a_revise_rounds_revision_that_did_not_roll_up_says_why_from_the_ended_runs_rows():
    failed = [{"kind": "build", "ok": 0, "verdict": "failed", "result_json": {"error": "node 'build' patch_empty: x"}}]
    rows = [{"kind": "task", "task_id": "t1", "phase": "p1", "state": "ready"}]
    rolled = [{"phase": "p1", "task_id": "t1"}]
    facts = worker.lane_facts(rows, rolled, "p1", (1, "revise"), [], "r2", "", "p1-rev-1", failed)
    assert facts.revision == "its build failed: node 'build' patch_empty: x"
    verdict = worker.lane_verdict(_claim(), facts)
    assert verdict.reason == f"review round 1 asked for a revision, which did not roll up: {facts.revision}"
    # A revision some run rolled up, or a round that is not a revise, has nothing to say.
    landed = [*rolled, {"phase": "p1", "task_id": "p1-rev-1"}]
    assert worker.lane_facts(rows, landed, "p1", (1, "revise"), [], "r2", "", "p1-rev-1", failed).revision == ""
    assert worker.lane_facts(rows, rolled, "p1", (1, "approve"), [], "r2", "", "p1-rev-1", failed).revision == ""


def _smoke(run: str, ok: int, sha: str = "a1", reason: str = "", fault: bool = False) -> dict[str, object]:
    return {"run_id": run, "ok": ok, "verdict": "passed" if ok else "failed", "subject_sha": sha,
            "result_json": {"tip": sha, "reason": reason, "harness_fault": fault}}


def test_a_lanes_smoke_is_the_last_smoke_row_its_own_run_wrote_with_its_reason():
    failed, passed = _smoke("r1", 0, reason="the phase smoke failed: wiring"), _smoke("r1", 1)
    assert worker.lane_facts([], [], "p1", None, [passed, failed], "r1").smoke == phase_pick.SmokeSeen(
        False, "the phase smoke failed: wiring", 0)
    assert worker.lane_facts([], [], "p1", None, [failed, passed], "r1").smoke == phase_pick.SmokeSeen(
        True, "the phase smoke was passed", 0)
    assert worker.lane_facts([], [], "p1", None, [failed, passed], "r2").smoke is None  # another run's are not its own
    assert worker.lane_facts([], [], "p1", None, [{"run_id": "r1", "ok": 0, "result_json": None}], "r1").smoke == (
        phase_pick.SmokeSeen(False, "the phase smoke was not recorded", 0))


def test_a_smoke_row_that_says_it_is_reviewable_gives_a_smoke_that_is_and_a_row_without_the_key_does_not():
    row = _smoke("r1", 0, reason="the phase smoke failed: wiring")
    assert worker.lane_facts([], [], "p1", None, [row], "r1").smoke == phase_pick.SmokeSeen(
        False, "the phase smoke failed: wiring", 0)
    reviewable = {**row, "result_json": {**row["result_json"], "reviewable": True}}
    assert worker.lane_facts([], [], "p1", None, [reviewable], "r1").smoke == phase_pick.SmokeSeen(
        False, "the phase smoke failed: wiring", 0, reviewable=True)


def test_a_harness_fault_counts_every_harness_fault_of_the_phase_at_that_tip():
    why = "the phase smoke failed: harness fault: check 'smoke' could not run"
    rows = [_smoke("r1", 0, "a1", why, fault=True), _smoke("r1", 0, "a0", why, fault=True),
            _smoke("r1", 0, "a1", "the phase smoke failed: wiring"), _smoke("r2", 0, "a1", why, fault=True)]
    assert worker.lane_facts([], [], "p1", None, rows, "r2").smoke == phase_pick.SmokeSeen(False, why, 2)
    assert worker.lane_facts([], [], "p1", None, rows[:1], "r1").smoke == phase_pick.SmokeSeen(False, why, 1)


def _timed_out_smoke(run: str, host: str, sha: str = "a1") -> dict[str, object]:
    return {"run_id": run, "ok": 0, "verdict": "failed", "subject_sha": sha,
            "result_json": {"tip": sha, "host": host, "reason": "the phase smoke failed: slow timed out", "harness_fault": True,
                            "checks": [{"name": "slow", "passed": False, "outcome": "timed_out", "exit_code": None}]}}


def test_a_timed_out_smoke_counts_the_phases_timed_out_smokes_on_its_own_host_in_any_run_and_at_any_tip():
    rows = [_timed_out_smoke("r1", "host-a", "a0"), _timed_out_smoke("r1", "host-b"), _timed_out_smoke("r2", "host-a")]
    assert worker.lane_facts([], [], "p1", None, rows, "r2").smoke.host_timeouts == 2
    assert worker.lane_facts([], [], "p1", None, rows[:2], "r1").smoke.host_timeouts == 1
    plain = [*rows, _smoke("r3", 0, "a1", "the phase smoke failed: wiring")]
    assert worker.lane_facts([], [], "p1", None, plain, "r3").smoke.host_timeouts == 0  # this row is no timeout


def _timeout_facts(timeouts: int) -> worker.LaneFacts:
    smoke = phase_pick.SmokeSeen(False, "the phase smoke failed: slow timed out", 1, timeouts)
    return worker.LaneFacts(("t1",), ("t1",), None, smoke)


def test_a_first_smoke_timeout_goes_back_with_its_attempt_counted_and_no_refusal():
    found, refusal = worker.lane_outcome(_claim(), _timeout_facts(1))
    assert (found.kind, found.refund, refusal) == ("retry", False, None)


def test_a_second_smoke_timeout_on_this_worker_goes_back_at_once_unspent_with_a_machine_refusal():
    found, refusal = worker.lane_outcome(_claim(), _timeout_facts(2))
    assert (found.kind, found.refund, found.wait_s) == ("retry", True, 0)
    assert refusal is not None and refusal.kind == "machine" and "timed out 2 times on this machine" in refusal.reason
    assert machine_refusal.refunds_of(found.reason) == 1


def test_a_second_smoke_timeout_past_the_refund_cap_counts_its_attempt_again():
    claim = _claim()
    claim.row["reason"] = machine_refusal.with_refunds("this machine cannot launch it (machine): x", machine_refusal.REFUNDS)
    found, refusal = worker.lane_outcome(claim, _timeout_facts(2))
    assert (found.kind, found.refund) == ("retry", False)
    assert refusal is not None


def test_a_smoke_that_failed_for_a_real_test_failure_is_still_failed():
    facts = worker.LaneFacts(("t1",), ("t1",), None, phase_pick.SmokeSeen(False, "the phase smoke failed: wiring"))
    found, refusal = worker.lane_outcome(_claim(), facts)
    assert (found.kind, found.outcome, refusal) == ("quarantine", "failed", None)


def test_every_other_live_lane_of_the_phase_is_an_older_claims_and_is_stopped_before_the_new_one_starts():
    live = [{"run": "ship.p1-1", "pid": 11, "state": "running"}, {"run": "ship.p1-2", "pid": 12, "state": "fenced"},
            {"run": "ship.p1-3", "pid": 13, "state": "running"}]
    assert worker.stale_lanes(live, "ship.p1-3") == [worker.Running("ship.p1-1", 11), worker.Running("ship.p1-2", 12)]
    assert worker.stale_lanes([], "ship.p1-3") == []


def test_an_ended_initiative_review_is_judged_by_its_round_and_suite_and_a_phase_by_its_tasks():
    """D2: the claim's row kind picks the verdict; an initiative review has no tasks of its own to count."""
    from harness import initiative_review
    from harness.store_phases import Claim

    review = Claim("ship", initiative_review.QUEUE_PHASE, 2, "2026-11-20T10:01:00Z",
                   {"attempts": 1, "kind": initiative_review.KIND})
    passed = initiative_review.SuiteSeen(True, "a" * 40)
    approved = worker.lane_verdict(review, worker.LaneFacts((), (), (2, "approve"), None, "", passed))
    assert (approved.kind, approved.outcome) == ("ack", "approved")
    revised = worker.lane_verdict(review, worker.LaneFacts((), (), (1, "revise"), None, "dedupe"))
    assert (revised.kind, revised.outcome, revised.reason) == (
        "ack", "revised", "the initiative review's round 1 asked for revise-1: dedupe")
    # A build row is `phase_pick.lane_verdict`'s, as before: its approve round acks it; with no round and its task not
    # rolled up it is retried.
    build = worker.lane_verdict(_claim(), worker.LaneFacts(("t1",), (), (2, "approve"), None, "", passed))
    assert (build.kind, build.outcome) == ("ack", "approved")
    assert worker.lane_verdict(_claim(), worker.LaneFacts(("t1",), (), None, None)).kind == "retry"


def test_a_lane_that_gave_its_claim_up_after_a_good_check_costs_the_phase_no_attempt():
    """A lane's lost mark after a good check: the store lost the claim, not the phase. A retry goes back refunded,
    even on the last attempt, with the episode's count one up; what the store holds still decides an ack."""
    lost = worker.LaneFacts(("t1",), (), None, None, lost="the claim could not be read: StoreDeadline: silent",
                            checked=True)
    retried = worker.lane_verdict(_claim(), lost)
    assert (retried.kind, retried.refund) == ("retry", True)
    assert retried.reason.startswith("the lane gave its claim up (the claim could not be read: StoreDeadline: silent)")
    assert phase_pick.refunds_of(retried.reason) == (1, False)
    last = worker.lane_verdict(_claim_attempts(phase_pick.MAX_ATTEMPTS), lost)
    assert (last.kind, last.refund) == ("retry", True)
    counted = worker.lane_verdict(_claim_attempts(phase_pick.MAX_ATTEMPTS), worker.LaneFacts(("t1",), (), None, None))
    assert (counted.kind, counted.outcome) == ("quarantine", "failed")
    approved = worker.lane_verdict(_claim(), worker.LaneFacts(("t1",), ("t1",), (1, "approve"), None, lost="gone",
                                                              checked=True))
    assert (approved.kind, approved.outcome) == ("ack", "approved")


def test_a_lane_lost_at_its_first_check_counts_its_attempt():
    """No check read the lease (a wrong password, pg_hba refusing the role, a store at another version): the fault
    comes back on every retry, so the attempt counts and the phase runs out of them as any other would."""
    first = worker.LaneFacts(("t1",), (), None, None, lost="the claim could not be read (OperationalError: password "
                             "authentication failed), and no earlier check read its lease")
    retried = worker.lane_verdict(_claim(), first)
    assert (retried.kind, retried.refund) == ("retry", False)
    assert retried.reason.startswith("the lane gave its claim up (the claim could not be read (OperationalError")
    assert "counted, at its first check" in retried.reason and phase_pick.refunds_of(retried.reason) == (0, False)
    last = worker.lane_verdict(_claim_attempts(phase_pick.MAX_ATTEMPTS), first)
    assert (last.kind, last.outcome) == ("quarantine", "failed")


def _released(claim, verdict, attempts):
    """The claim the worker's next claim of the row reads after `settle` released it with `verdict`: its reason (the
    refund tag carried) and its attempts, as `store_phases.release` and `claim_next` leave them."""
    from harness.store_phases import Claim

    reason = phase_pick.carry_refunds(str(claim.row.get("reason") or ""), verdict.reason)
    return Claim("ship", "p1", claim.epoch + 1, "2026-11-20T10:01:00Z",
                 {"attempts": attempts - (1 if verdict.refund else 0) + 1, "reason": reason})


def test_the_fourth_lost_lane_of_an_episode_counts_its_attempt():
    lost = worker.LaneFacts(("t1",), (), None, None, lost="the claim could not be read: StoreDeadline: silent",
                            checked=True)
    claim = _claim()
    for n in range(1, phase_pick.LOST_REFUNDS + 1):
        found = worker.lane_verdict(claim, lost)
        assert (found.kind, found.refund, phase_pick.refunds_of(found.reason)) == ("retry", True, (n, False))
        claim = _released(claim, found, worker.attempts_of(claim))
    assert worker.attempts_of(claim) == 1  # three losses, none counted
    fourth = worker.lane_verdict(claim, lost)
    assert (fourth.kind, fourth.refund) == ("retry", False)
    assert "counted, after 3 refunded this episode" in fourth.reason
    assert phase_pick.refunds_of(fourth.reason) == (phase_pick.LOST_REFUNDS, False)
    claim = _released(claim, fourth, worker.attempts_of(claim))
    claim = _released(claim, worker.lane_verdict(claim, lost), worker.attempts_of(claim))
    assert (worker.lane_verdict(claim, lost).kind, worker.attempts_of(claim)) == ("quarantine", phase_pick.MAX_ATTEMPTS)


def _claim_attempts(attempts: int):
    from harness.store_phases import Claim

    return Claim("ship", "p1", 1, "2026-11-20T10:01:00Z", {"attempts": attempts})


class _FakeConn:
    def __init__(self, how: str) -> None:
        self.how = how
        self.closed = False

    def limit(self, _s: float) -> _FakeConn:
        return self

    def within(self, _s: float):
        import contextlib

        return contextlib.nullcontext(self)

    def close(self) -> None:
        self.closed = True


def _opens(monkeypatch, tmp_path, scoped_wait_s: float = 0.0) -> list[str]:
    import time

    from agent_tools import run_store
    from harness import store_migrate, store_scoped

    opened: list[str] = []

    def migrating(_url: str, _now: str) -> _FakeConn:
        opened.append("open_store")
        return _FakeConn("open_store")

    def scoped(_url: str) -> _FakeConn:
        time.sleep(scoped_wait_s)
        opened.append("open_scoped")
        return _FakeConn("open_scoped")

    monkeypatch.setattr(run_store, "store_url_for", lambda _d: "postgresql://w@127.0.0.1:1/cox")
    monkeypatch.setattr(store_migrate, "open_store", migrating)
    monkeypatch.setattr(store_scoped, "open_scoped", scoped)
    return opened


def test_only_the_main_store_s_first_open_migrates_and_every_reopen_is_scoped(monkeypatch, tmp_path):
    opened = _opens(monkeypatch, tmp_path)
    main = worker_ports.Store(tmp_path)
    assert main.call(lambda c: c.how) == "open_store"

    def fail(_c):
        raise OSError("the store restarted")

    with pytest.raises(OSError):
        main.call(fail)
    assert main.call(lambda c: c.how) == "open_scoped"  # a reopen mid-claim never migrates
    beats = worker_ports.Store(tmp_path, call_s=phase_pick.HEARTBEAT_CALL_S, migrate=False)
    assert beats.call(lambda c: c.how) == "open_scoped"
    assert opened == ["open_store", "open_scoped", "open_scoped"]


def test_a_heartbeat_s_reopen_on_a_silent_store_ends_within_the_call_s_bound(monkeypatch, tmp_path):
    import time

    from harness.store_dialect import StoreDeadline

    _opens(monkeypatch, tmp_path, scoped_wait_s=5.0)
    beats = worker_ports.Store(tmp_path, call_s=0.5, migrate=False)
    started = time.monotonic()
    with pytest.raises(StoreDeadline):
        beats.call(lambda c: c.how)
    assert time.monotonic() - started < 1.5


def test_the_lane_s_lost_mark_is_read_once_by_the_worker(tmp_path):
    from harness.phase_lane import lost_path, write_lost

    path = lost_path(tmp_path, "ship.p1-1")
    assert worker_ports._take_lost(path) == ("", False)  # a lane that kept its claim writes none
    write_lost(path, "the claim could not be read:\n StoreDeadline: silent", lambda line: None, checked=True)
    assert worker_ports._take_lost(path) == ("the claim could not be read: StoreDeadline: silent", True)
    assert not path.exists() and worker_ports._take_lost(path) == ("", False)
    write_lost(path, "no earlier check read its lease", lambda line: None)
    assert worker_ports._take_lost(path) == ("no earlier check read its lease", False)
    path.write_text("an older lane's plain mark\n", encoding="utf-8")  # says nothing of a check: counted
    assert worker_ports._take_lost(path) == ("an older lane's plain mark", False)
