from agent_tools import doctor

ENV = "/units/garage.env"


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
