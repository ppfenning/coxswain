import os

from conftest import HOST_DIR_VARS, vars_under_home

from agent_tools import setup_receipts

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


def test_an_unset_or_empty_name_is_not_reported():
    assert vars_under_home({"COXSWAIN_HOME": ""}, HOST_DIR_VARS, HOME) == ()


def test_a_root_or_empty_home_matches_nothing():
    assert vars_under_home({"XDG_DATA_HOME": "/share"}, HOST_DIR_VARS, "/") == ()
    assert vars_under_home({"XDG_DATA_HOME": "/share"}, HOST_DIR_VARS, "") == ()


def test_the_host_variables_are_cleared_and_receipts_resolve_under_a_redirected_home(tmp_path):
    assert [n for n in HOST_DIR_VARS if n in os.environ] == []
    tool_dir = setup_receipts.default_tool_dir(os.environ, str(tmp_path))
    assert tool_dir == f"{tmp_path}/.local/share/uv/tools"
