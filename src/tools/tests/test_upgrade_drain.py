"""The edge upgrade's drain: the verdict, the exit code, whether to activate afterwards and the lane count, on literals."""

from __future__ import annotations

import pytest

from agent_tools import upgrade_drain as ud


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

    def __init__(self, reads: list[tuple[bool, str | None]], counts: list[int | None]) -> None:
        self.t = 0.0
        self.reads = reads
        self.counts = counts
        self.sleeps = 0

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        self.sleeps += 1

    def io(self) -> ud.DrainIO:
        return ud.DrainIO(lambda host: self.reads.pop(0), lambda host: self.counts.pop(0), lambda argv: (0, ""),
                          lambda: self.t, self.sleep)


def test_a_lane_count_that_goes_unreadable_mid_wait_is_waited_through_not_taken_for_drained():
    clock = _Clock([(True, "draining")] * 3, [1, None, 0])
    assert ud.drain(clock.io(), "host-a", "draining", "tester", timeout_s=60.0, poll_s=5.0) == (ud.DRAINED, "")
    assert clock.sleeps == 2


def test_a_store_that_cannot_be_read_does_not_drain_even_with_no_live_run_counted():
    clock = _Clock([(False, None)] * 20, [0] * 20)
    assert ud.drain(clock.io(), "host-a", "draining", "tester", timeout_s=10.0, poll_s=5.0) == (ud.TIMED_OUT, "")
