"""The edge upgrade's drain: the verdict, whether to activate afterwards, the lane count and the printed lines, on literals."""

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


@pytest.mark.parametrize(("before", "activate"), [("active", True), ("draining", False), ("deploy_only", False), (None, False)])
def test_only_a_row_that_was_active_is_activated_afterwards(before, activate):
    assert ud.should_activate(before) is activate
    assert ud.needs_drain_write(before) is activate


def test_live_runs_are_counted_on_the_host_and_a_lane_with_no_host_belongs_to_the_local_one():
    lanes = [("run-1", None), ("run-2", "host-a"), ("run-3", "host-b"), ("run-4", "host-a")]
    assert ud.live_run_count(lanes, "host-a", "host-a") == 3
    assert ud.live_run_count(lanes, "host-b", "host-a") == 1
    assert ud.live_run_count([], "host-a", "host-a") == 0


def test_the_printed_lines():
    assert ud.reactivate_line("host-a") == "cox host activate host-a"
    assert ud.line_would_drain("host-a", "active") == "would drain host host-a and wait for its live runs to end"
    assert ud.line_would_drain("host-a", "deploy_only") == (
        "host host-a is deploy_only; would write no state and wait for its live runs to end")
    assert ud.line_would_activate("host-a", "active") == "would activate host host-a"
    assert ud.line_would_activate("host-a", "draining") == "would leave host host-a draining"
    assert ud.line_no_row("host-a").startswith("note: no hosts row for host-a")
    assert ud.line_timed_out("host-a", 1800.0, True) == (
        "refusing: host host-a still has live runs after 1800s; nothing moved; host host-a is active again")
    assert ud.line_left_draining("host-a") == (
        "edge: host host-a is left draining; once it is safe to take lanes, run `cox host activate host-a`")
    assert ud.line_activate_failed("host-a") == "edge: warning: host host-a could not be set active; run `cox host activate host-a`"
