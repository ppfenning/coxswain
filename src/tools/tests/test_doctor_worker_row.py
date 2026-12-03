from agent_tools import doctor

_QUIET = {"check": "worker unit", "ok": True, "detail": "no active hosts row with capacity"}


def test_no_hosts_row_has_nothing_to_check():
    assert doctor.worker_unit_row(False, 0, False) == _QUIET


def test_an_inactive_row_with_capacity_has_nothing_to_check():
    assert doctor.worker_unit_row(False, 2, False) == _QUIET


def test_an_active_row_with_zero_capacity_has_nothing_to_check():
    assert doctor.worker_unit_row(True, 0, False) == _QUIET


def test_an_active_row_with_capacity_and_no_unit_warns_without_failing_the_exit_code():
    row = doctor.worker_unit_row(True, 2, False)
    assert row["check"] == "worker unit" and row["ok"] is True and row["warn"] is True
    assert "cox worker service --install" in row["detail"]
    assert doctor.exit_code([row]) == 0


def test_an_active_row_with_capacity_and_a_unit_is_ok():
    assert doctor.worker_unit_row(True, 2, True) == {"check": "worker unit", "ok": True, "detail": "worker unit installed"}
