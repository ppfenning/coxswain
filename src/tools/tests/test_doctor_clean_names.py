from agent_tools import cli_doctor, doctor

ENV = "/units/garage.env"
ACTIVE = {"name": "host-a", "state": "active", "capacity": 2}


def test_a_machine_that_is_not_a_lane_host_is_ok():
    row = doctor.privacy_check_names_row(False, False, None, ENV)
    assert row == {"check": "privacy check names", "ok": True, "detail": "not a lane host"}


def test_a_lane_host_with_no_value_fails_and_names_the_file():
    row = doctor.privacy_check_names_row(True, True, None, ENV)
    assert row["ok"] is False
    assert "COXSWAIN_CLEAN_DENY" in row["detail"] and ENV in row["detail"] and "cox setup unit-env" in row["detail"]


def test_a_lane_host_with_an_empty_value_fails():
    assert doctor.privacy_check_names_row(True, True, "", ENV)["ok"] is False


def test_a_lane_host_with_no_file_still_names_the_file():
    row = doctor.privacy_check_names_row(True, False, None, ENV)
    assert row["ok"] is False and ENV in row["detail"]


def test_an_uncompilable_value_fails_and_is_not_echoed():
    row = doctor.privacy_check_names_row(True, True, "acme[", ENV)
    assert row["ok"] is False
    assert "not a usable regex" in row["detail"]
    assert "acme[" not in row["detail"]


def test_a_usable_value_is_ok_and_is_not_echoed():
    row = doctor.privacy_check_names_row(True, True, "acme|globex", ENV)
    assert row["ok"] is True
    assert "acme" not in row["detail"]


def test_an_active_row_named_by_the_hostname_is_a_lane_host():
    assert cli_doctor._is_lane_host([ACTIVE], (), ("host-a",)) is True


def test_a_profile_declared_lane_host_with_no_table_row_is_a_lane_host():
    assert cli_doctor._is_lane_host([], ("host-a",), ("host-a",)) is True


def test_a_row_named_by_an_fqdn_meets_the_short_hostname_and_the_reverse():
    fqdn_row = {**ACTIVE, "name": "Host-A.example"}
    assert cli_doctor._is_lane_host([fqdn_row], (), ("host-a",)) is True
    assert cli_doctor._is_lane_host([ACTIVE], (), ("host-a.example",)) is True
    assert cli_doctor._is_lane_host([], ("host-a.example",), ("host-a", "host-a.example")) is True


def test_an_inactive_or_zero_capacity_row_is_not_a_lane_host():
    assert cli_doctor._is_lane_host([{**ACTIVE, "state": "retired"}], (), ("host-a",)) is False
    assert cli_doctor._is_lane_host([{**ACTIVE, "capacity": 0}], (), ("host-a",)) is False


def test_a_machine_named_in_neither_the_table_nor_the_profile_is_not_a_lane_host():
    assert cli_doctor._is_lane_host([{**ACTIVE, "name": "host-b"}], ("host-c",), ("host-a",)) is False
    assert cli_doctor._is_lane_host([{**ACTIVE, "name": "10.0.0.2"}], (), ("10.0.0.1",)) is False
