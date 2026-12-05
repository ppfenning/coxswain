from agent_tools.phase_all_dropped import phase_all_dropped


def test_a_phase_of_only_dropped_tasks_is_all_dropped():
    rows = [{"phase": "revise-1", "state": "dropped"}, {"phase": "revise-1", "state": "dropped"}]
    assert phase_all_dropped(rows, "revise-1") is True


def test_one_ready_task_among_dropped_ones_is_not_all_dropped():
    rows = [{"phase": "p1", "state": "dropped"}, {"phase": "p1", "state": "ready"}]
    assert phase_all_dropped(rows, "p1") is False


def test_a_phase_with_no_rows_is_not_all_dropped():
    assert phase_all_dropped([], "p1") is False
    assert phase_all_dropped([{"phase": "p2", "state": "dropped"}], "p1") is False


def test_a_mixed_done_and_dropped_phase_is_not_all_dropped():
    rows = [{"phase": "p1", "state": "done"}, {"phase": "p1", "state": "dropped"}]
    assert phase_all_dropped(rows, "p1") is False


def test_other_phases_do_not_count_against_the_asked_one():
    rows = [{"phase": "p1", "state": "dropped"}, {"phase": "p2", "state": "ready"}]
    assert phase_all_dropped(rows, "p1") is True
