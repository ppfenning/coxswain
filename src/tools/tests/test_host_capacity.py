from agent_tools.host_capacity import CAPACITY_KEY, capacity_record


def test_the_key_is_capacity():
    assert CAPACITY_KEY == "capacity"


def test_a_full_reading_gives_all_five_fields():
    assert capacity_record(8, 2048.0, 1.5, 1, 3) == {
        "cores": 8, "free_mem_mb": 2048.0, "load_avg": 1.5, "lanes_busy": 1, "lanes_free": 2,
    }


def test_a_host_with_no_memory_reading_reports_null_memory_and_keeps_the_rest():
    assert capacity_record(8, None, 1.5, 1, 3) == {
        "cores": 8, "free_mem_mb": None, "load_avg": 1.5, "lanes_busy": 1, "lanes_free": 2,
    }


def test_more_busy_lanes_than_configured_leaves_none_free():
    assert capacity_record(4, 512.0, 0.0, 5, 3)["lanes_free"] == 0


def test_a_missing_lane_count_makes_lanes_free_null():
    assert capacity_record(4, 512.0, 0.0, None, 3)["lanes_free"] is None
    assert capacity_record(4, 512.0, 0.0, 2, None) == {
        "cores": 4, "free_mem_mb": 512.0, "load_avg": 0.0, "lanes_busy": 2, "lanes_free": None,
    }
