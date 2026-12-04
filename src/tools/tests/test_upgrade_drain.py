"""The edge upgrade's drain: the verdict, the exit code, whether to activate afterwards and the lane count, on literals."""

from __future__ import annotations

import pytest

from agent_tools import upgrade_drain as ud
from agent_tools import upgrade_edge


def test_a_draining_row_with_no_live_run_is_drained():
    assert ud.drain_verdict("draining", 0, 0.0, 60.0) == ud.DRAINED


def test_a_deploy_only_row_with_no_live_run_is_drained_too():
    assert ud.drain_verdict("deploy_only", 0, 5.0, 60.0) == ud.DRAINED


def test_a_live_run_is_waited_for_until_the_timeout():
    assert ud.drain_verdict("draining", 2, 59.9, 60.0) == ud.WAIT
    assert ud.drain_verdict("draining", 2, 60.0, 60.0) == ud.TIMED_OUT


def test_a_row_that_still_takes_lanes_is_never_drained():
    assert ud.drain_verdict("active", 0, 1.0, 60.0) == ud.WAIT
    assert ud.drain_verdict("active", 0, 61.0, 60.0) == ud.TIMED_OUT


def test_an_unreadable_row_is_not_drained():
    assert ud.drain_verdict(None, 0, 1.0, 60.0) == ud.WAIT


def test_a_lane_count_that_could_not_be_read_is_not_zero_live_runs():
    assert ud.drain_verdict("draining", None, 0.0, 1800.0) == ud.WAIT
    assert ud.drain_verdict("draining", None, 1800.0, 1800.0) == ud.TIMED_OUT


@pytest.mark.parametrize(("before", "active"), [("active", True), ("draining", False), ("deploy_only", False), (None, False)])
def test_only_an_active_row_is_written_draining_and_activated_afterwards(before, active):
    assert ud.was_active(before) is active


@pytest.mark.parametrize(
    ("verdict", "before", "outcome"),
    [
        (ud.DRAINED, "active", (None, False)),
        (ud.FAILED, "active", (2, False)),
        (ud.TIMED_OUT, "active", (2, True)),
        (ud.TIMED_OUT, "deploy_only", (2, False)),
    ],
)
def test_the_verdict_decides_the_exit_code_and_whether_the_row_is_given_back(verdict, before, outcome):
    assert ud.begin_outcome(verdict, before) == outcome


@pytest.mark.parametrize(
    ("before", "outcome", "decision"),
    [
        ("active", ud.UPGRADED, ud.ACTIVATE),
        ("active", ud.NOTHING_MOVED, ud.ACTIVATE),
        ("active", ud.ROLLED_BACK, ud.ACTIVATE),
        ("active", ud.RESYNC_OK, ud.ACTIVATE),
        ("active", ud.NOT_ROLLED_BACK, ud.LEAVE),
        ("active", ud.ROLLBACK_FAILED, ud.LEAVE),
        ("active", ud.RESYNC_FAILED, ud.LEAVE),
        ("active", "unheard_of", ud.LEAVE),
        ("draining", ud.UPGRADED, ud.NOTHING),
        ("draining", ud.ROLLBACK_FAILED, ud.NOTHING),
        ("deploy_only", ud.ROLLED_BACK, ud.NOTHING),
        (None, ud.UPGRADED, ud.NOTHING),
    ],
)
def test_the_end_of_the_upgrade_activates_leaves_or_leaves_alone_the_row(before, outcome, decision):
    assert ud.end_decision(before, outcome) == decision


def test_live_runs_are_counted_on_the_host_and_a_lane_with_no_host_belongs_to_the_local_one():
    lanes = [("run-1", None), ("run-2", "host-a"), ("run-3", "host-b"), ("run-4", "host-a")]
    assert ud.live_run_count(lanes, "host-a", "host-a") == 3
    assert ud.live_run_count(lanes, "host-b", "host-a") == 1
    assert ud.live_run_count([], "host-a", "host-a") == 0


class _Clock:
    """A clock only a sleep moves, and a host row that reads `draining` with the live counts it is given in turn."""

    def __init__(self, reads: list[tuple[bool, str | None]], counts: list[int | None],
                 write: tuple[int, str] = (0, "")) -> None:
        self.t = 0.0
        self.reads = reads
        self.counts = counts
        self.write = write
        self.written: list[str] = []
        self.sleeps = 0

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        self.sleeps += 1

    def record(self, argv: list[str]) -> tuple[int, str]:
        self.written.append(argv[3])
        return self.write

    def io(self) -> ud.DrainIO:
        return ud.DrainIO(lambda host: self.reads.pop(0), lambda host: self.counts.pop(0), self.record,
                          lambda: self.t, self.sleep)


def test_a_lane_count_that_goes_unreadable_mid_wait_is_waited_through_not_taken_for_drained():
    clock = _Clock([(True, "draining")] * 3, [1, None, 0])
    assert ud.drain(clock.io(), "host-a", "draining", "tester", timeout_s=60.0, poll_s=5.0) == (ud.DRAINED, "")
    assert clock.sleeps == 2


def test_a_drain_waits_for_a_claim_to_end_after_writing_draining():
    clock = _Clock([(True, "draining")] * 4, [1, 1, 1, 0])
    assert ud.drain(clock.io(), "host-a", "active", "tester", timeout_s=100.0, poll_s=5.0) == (ud.DRAINED, "")
    assert clock.written == ["draining"] and clock.sleeps == 3


def test_a_drain_with_a_claim_that_never_ends_times_out_at_the_timeout():
    clock = _Clock([(True, "draining")] * 10, [1] * 10)
    assert ud.drain(clock.io(), "host-a", "active", "tester", timeout_s=20.0, poll_s=5.0) == (ud.TIMED_OUT, "")
    assert clock.t == 20.0


def test_a_drain_whose_draining_write_is_refused_fails_before_any_poll():
    clock = _Clock([], [], write=(1, "store refused"))
    assert ud.drain(clock.io(), "host-a", "active", "tester") == (ud.FAILED, "store refused")
    assert clock.sleeps == 0


def _seconds(systemd_span: str) -> int:
    return int(systemd_span.removesuffix("min")) * 60


def test_the_drain_waits_less_than_the_timer_unit_runs_so_a_timeout_returns_the_row_before_systemd_kills_the_upgrade():
    assert _seconds("30min") == 1800
    assert _seconds(upgrade_edge.SERVICE_TIMEOUT) > ud.DRAIN_TIMEOUT_S


@pytest.mark.parametrize("state, by, record, released", [
    ("draining", "edge-upgrade", None, True),
    ("draining", "edge-upgrade", {"outcome": "upgraded"}, True),
    ("draining", "edge-upgrade", {"outcome": "not_rolled_back"}, False),
    ("draining", "edge-upgrade", {"outcome": "rollback_failed"}, False),
    ("draining", "operator", None, False),
    ("draining", None, None, False),
    ("active", "edge-upgrade", None, False),
    ("deploy_only", "edge-upgrade", None, False),
    (None, None, None, False),
])
def test_a_run_that_moves_nothing_activates_only_a_row_the_edge_upgrade_left_draining_and_not_on_purpose(state, by, record, released):
    assert ud.release_on_noop(state, by, "edge-upgrade", record) is released


@pytest.mark.parametrize("state, by, read", [
    ("draining", "edge-upgrade", "active"),
    ("draining", "operator", "draining"),
    ("draining", None, "draining"),
    ("deploy_only", "edge-upgrade", "deploy_only"),
    ("active", "edge-upgrade", "active"),
])
def test_a_draining_row_the_edge_upgrade_wrote_reads_as_active_and_any_other_is_left_as_it_is(state, by, read):
    assert ud.own_state(state, by, "edge-upgrade") == read


def test_a_store_that_cannot_be_read_does_not_drain_even_with_no_live_run_counted():
    clock = _Clock([(False, None)] * 20, [0] * 20)
    assert ud.drain(clock.io(), "host-a", "draining", "tester", timeout_s=10.0, poll_s=5.0) == (ud.TIMED_OUT, "")
