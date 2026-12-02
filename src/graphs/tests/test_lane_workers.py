from harness import lane_plan
from harness.lane_workers import (
    LANE_CAPACITY_VAR,
    XDIST_VAR,
    check_env,
    lane_workers,
    lane_workers_from,
    task_gate_workers,
    workers_env,
)


def test_the_variable_names():
    assert LANE_CAPACITY_VAR == "COX_LANE_CAPACITY"
    assert XDIST_VAR == "PYTEST_XDIST_AUTO_NUM_WORKERS"


def test_cores_are_divided_among_the_lanes():
    assert lane_workers(12, 3) == 4


def test_a_lane_never_gets_fewer_than_one_worker():
    assert lane_workers(2, 8) == 1


def test_a_capacity_below_one_counts_as_one():
    assert lane_workers(6, 0) == 6
    assert lane_workers(6, -4) == 6


def test_cores_below_one_count_as_one():
    assert lane_workers(0, 2) == 1
    assert lane_workers(-3, 1) == 1


def test_a_stated_capacity_gives_the_worker_count():
    assert lane_workers_from({LANE_CAPACITY_VAR: "3"}, 12) == 4


def test_an_unusable_capacity_is_none():
    for stated in ({}, {LANE_CAPACITY_VAR: ""}, {LANE_CAPACITY_VAR: "abc"}, {LANE_CAPACITY_VAR: "0"}):
        assert lane_workers_from(stated, 12) is None


def test_the_incident_lane_gives_each_task_one_worker_and_the_gate_four():
    """2026-12-01: 14 cores, 3 lanes, `hosts.threads` 0, so 4 tasks at once."""
    threads = lane_plan.threads(0, 14, 3)
    assert task_gate_workers(14, 3, threads) == (1, 4)
    assert task_gate_workers(14, 3, 3) == (1, 4)
    assert task_gate_workers(14, 3, 1) == (4, 4)


def test_the_lanes_of_a_machine_never_ask_for_more_workers_than_it_has_cores():
    assert task_gate_workers(14, 3, 4) == (1, 4)
    assert task_gate_workers(6, 3, 2) == (1, 2)
    assert task_gate_workers(36, 3, 3) == (4, 12)
    assert task_gate_workers(4, 3, 2) == (1, 1)  # one worker is the floor, even past the cores


def test_parallel_tasks_share_the_cores_when_no_capacity_is_stated():
    assert lane_workers_from({}, 12, 3) == 4


def test_a_capacity_of_zero_still_divides_by_the_parallel_tasks():
    assert lane_workers_from({LANE_CAPACITY_VAR: "0"}, 12, 3) == 4


def test_capacity_and_parallel_tasks_multiply_into_the_divisor():
    assert lane_workers_from({LANE_CAPACITY_VAR: "2"}, 12, 4) == 1
    assert lane_workers_from({LANE_CAPACITY_VAR: "3"}, 14, 3) == 1
    assert lane_workers_from({LANE_CAPACITY_VAR: "3"}, 36, 3) == 4
    assert lane_workers_from({LANE_CAPACITY_VAR: "3"}, 12, 1) == 4


def test_one_task_and_no_capacity_is_none():
    assert lane_workers_from({}, 12, 1) is None


def test_the_epic_level_check_gets_the_capacity_share_alone():
    """14 cores, capacity 3, 3 parallel tasks: a task check gets 1 worker, the level check that runs alone gets 4."""
    assert lane_workers_from({LANE_CAPACITY_VAR: "3"}, 14, 3) == 1
    assert lane_workers_from({LANE_CAPACITY_VAR: "3"}, 14) == 4
    assert lane_workers_from({}, 14) is None


def test_the_epic_gate_share_is_none_without_a_capacity_whatever_the_parallel_tasks():
    """The epic entry point's two calls: 3 parallel tasks share the cores, and a gate check with no capacity gets no cap."""
    assert (lane_workers_from({}, 14, 3), lane_workers_from({}, 14)) == (4, None)
    assert (lane_workers_from({LANE_CAPACITY_VAR: "3"}, 14, 3), lane_workers_from({LANE_CAPACITY_VAR: "3"}, 14)) == (1, 4)


def test_workers_env_sets_the_xdist_variable():
    assert workers_env({}, 4) == {XDIST_VAR: "4"}


def test_an_operator_set_xdist_variable_is_left_alone():
    assert workers_env({XDIST_VAR: "16"}, 4) == {}


def test_workers_env_does_not_mutate_its_input():
    environ = {"HOME": "/h"}
    workers_env(environ, 4)
    assert environ == {"HOME": "/h"}


def test_check_env_adds_the_worker_count_to_the_whole_environment():
    assert check_env({"HOME": "/h"}, 20, 5) == {"HOME": "/h", XDIST_VAR: "4"}


def test_check_env_without_a_usable_capacity_is_none():
    assert check_env({"HOME": "/h"}, 20, 0) is None
    assert check_env({"HOME": "/h"}, 20, -1) is None
    assert check_env({"HOME": "/h"}, 20, None) is None


def test_check_env_keeps_an_operator_set_value():
    assert check_env({XDIST_VAR: "16"}, 20, 5) == {XDIST_VAR: "16"}


def test_check_env_takes_a_capacity_read_from_the_lane_variable():
    environ = {LANE_CAPACITY_VAR: "5"}
    assert check_env(environ, 20, int(environ[LANE_CAPACITY_VAR]))[XDIST_VAR] == "4"


def test_check_env_does_not_mutate_its_input():
    environ = {"HOME": "/h"}
    check_env(environ, 20, 5)
    assert environ == {"HOME": "/h"}
