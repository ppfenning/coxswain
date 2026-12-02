from datetime import UTC, datetime

from agent_tools.chair_status import status_lines, worker_lines

NOW = "2026-12-01T10:00:00Z"
CLOCK = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
UP = {"name": "host-a", "state": "up", "lanes": 3, "beat_at": "2026-12-01T09:59:50Z"}
STALE = {"name": "host-b", "state": "up", "lanes": 2, "beat_at": "2026-12-01T09:58:00Z"}
GONE = {"name": "host-c", "state": "up", "lanes": 1, "beat_at": "2026-12-01T07:00:00Z"}


def test_up_stale_and_gone_workers_are_listed_and_only_the_up_workers_lanes_are_counted() -> None:
    assert worker_lines([UP, STALE, GONE], NOW) == [
        "phase workers:",
        "  host-a: up, 3 lane(s), beat 10s ago",
        "  host-b: stale, 2 lane(s), beat 2m00s ago",
        "  host-c: gone, 1 lane(s), beat 3h00m ago",
        "  counted capacity: 3 lane(s); left out: host-b stale (beat 2m00s ago), host-c gone (beat 3h00m ago)",
    ]


def test_a_three_day_old_beat_reads_in_days_as_cox_worker_status_prints_it() -> None:
    old = {"name": "host-f", "state": "up", "lanes": 2, "beat_at": "2026-11-28T10:00:00Z"}
    assert worker_lines([old], NOW)[1] == "  host-f: gone, 2 lane(s), beat 3d00h ago"


def test_an_unreadable_store_is_said_in_place_of_the_worker_section() -> None:
    lines = status_lines(frozenset(), None, [], CLOCK, None, [], "", "OperationalError: no store")
    assert "phase workers: cannot read the store: OperationalError: no store" in lines


def test_all_workers_up_names_nobody_as_left_out() -> None:
    assert worker_lines([UP], NOW)[-1] == "  counted capacity: 3 lane(s)"


def test_a_stopped_worker_and_an_unreadable_beat_are_left_out() -> None:
    stopped = {"name": "host-d", "state": "stopped", "lanes": 4, "beat_at": "2026-12-01T09:59:59Z"}
    blank = {"name": "host-e", "state": "up", "lanes": 5, "beat_at": ""}
    assert worker_lines([stopped, blank], NOW)[1:] == [
        "  host-d: stopped, 4 lane(s), beat 1s ago",
        "  host-e: gone, 5 lane(s), beat unreadable",
        "  counted capacity: 0 lane(s); left out: host-d stopped (beat 1s ago), host-e gone (beat unreadable)",
    ]


def test_no_worker_rows_give_no_section() -> None:
    assert worker_lines([], NOW) == []
    assert not any("phase workers" in line for line in status_lines(frozenset(), None, [], CLOCK))


def test_status_lines_gain_the_section_after_the_queue_kinds() -> None:
    lines = status_lines(frozenset(), None, [], CLOCK, None, [UP, STALE], NOW)
    at = lines.index("phase workers:")
    assert lines[at - 1].startswith("  chair:") and lines[at + 3] == (
        "  counted capacity: 3 lane(s); left out: host-b stale (beat 2m00s ago)")
