import os

from conftest import HOST_DIR_VARS, leak_message, vars_under_home

HOME = "/home/user"
TMP = "/tmp/pytest-of-x/case"


def test_a_value_under_the_home_is_reported():
    assert vars_under_home({"XDG_DATA_HOME": HOME + "/.local/share"}, HOST_DIR_VARS, HOME) == ("XDG_DATA_HOME",)


def test_the_home_itself_is_reported():
    assert vars_under_home({"UV_TOOL_DIR": HOME + "/"}, HOST_DIR_VARS, HOME) == ("UV_TOOL_DIR",)


def test_a_tmp_path_is_not_reported():
    assert vars_under_home({"XDG_DATA_HOME": TMP + "/share"}, HOST_DIR_VARS, HOME) == ()


def test_a_sibling_directory_sharing_the_home_prefix_is_not_reported():
    assert vars_under_home({"XDG_STATE_HOME": HOME + "x/state"}, HOST_DIR_VARS, HOME) == ()


def test_an_unset_name_is_not_reported():
    assert vars_under_home({}, HOST_DIR_VARS, HOME) == ()


def test_an_empty_value_is_not_reported():
    assert vars_under_home({"COXSWAIN_HOME": ""}, HOST_DIR_VARS, HOME) == ()


def test_a_root_or_empty_home_matches_nothing():
    assert vars_under_home({"XDG_DATA_HOME": "/share"}, HOST_DIR_VARS, "/") == ()
    assert vars_under_home({"XDG_DATA_HOME": "/share"}, HOST_DIR_VARS, "") == ()


def test_the_leak_message_names_every_variable_left_under_the_home():
    env = {"XDG_DATA_HOME": HOME + "/share", "UV_TOOL_DIR": HOME + "/tools", "COXSWAIN_HOME": TMP}
    assert leak_message(env, HOST_DIR_VARS, HOME) == (
        f"test left XDG_DATA_HOME, UV_TOOL_DIR pointing under the real home {HOME}"
    )


def test_a_clean_environment_has_no_leak_message():
    assert leak_message({"XDG_DATA_HOME": TMP + "/share"}, HOST_DIR_VARS, HOME) is None


def test_the_host_variables_are_cleared_inside_a_test():
    assert [n for n in HOST_DIR_VARS if n in os.environ] == []
