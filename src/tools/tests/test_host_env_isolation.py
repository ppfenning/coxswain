import os

import pytest
from conftest import HOST_DIR_VARS, clear_host_dirs, leak_message, vars_under_home

from agent_tools.setup_receipts import default_tool_dir, read_tool_extras

HOME = "/home/user"
RECEIPT = '[tool]\nrequirements = [{ name = "pkg", extras = ["lake"] }]\n'


def test_a_value_under_the_home_is_reported():
    assert vars_under_home({"XDG_DATA_HOME": HOME + "/.local/share"}, HOST_DIR_VARS, HOME) == ("XDG_DATA_HOME",)


def test_the_home_itself_is_reported():
    assert vars_under_home({"UV_TOOL_DIR": HOME + "/"}, HOST_DIR_VARS, HOME) == ("UV_TOOL_DIR",)


def test_a_sibling_directory_sharing_the_home_prefix_is_not_reported():
    assert vars_under_home({"XDG_STATE_HOME": HOME + "x/state"}, HOST_DIR_VARS, HOME) == ()


def test_an_empty_value_or_a_root_or_empty_home_matches_nothing():
    assert vars_under_home({"COXSWAIN_HOME": ""}, HOST_DIR_VARS, HOME) == ()
    assert vars_under_home({"XDG_DATA_HOME": "/share"}, HOST_DIR_VARS, "/") == ()
    assert vars_under_home({"XDG_DATA_HOME": "/share"}, HOST_DIR_VARS, "") == ()


def test_the_leak_message_names_every_variable_left_under_the_home():
    env = {"XDG_DATA_HOME": HOME + "/share", "UV_TOOL_DIR": HOME + "/tools", "COXSWAIN_HOME": "/tmp/case"}
    assert leak_message(env, HOST_DIR_VARS, HOME) == (
        f"test left XDG_DATA_HOME, UV_TOOL_DIR pointing under the real home {HOME}"
    )


def test_the_host_variables_are_cleared_inside_a_test():
    assert [n for n in HOST_DIR_VARS if n != "AGENT_TOOLS_PROFILE" and n in os.environ] == []


def test_clearing_hides_a_real_receipt_the_host_points_at(tmp_path):
    receipt = tmp_path / "data" / "uv" / "tools" / "pkg" / "uv-receipt.toml"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(RECEIPT)
    home = str(tmp_path / "home")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        assert read_tool_extras(default_tool_dir(os.environ, home), "pkg") == ("lake",)
        clear_host_dirs(patch, tmp_path / "no-profile.yaml")
        assert read_tool_extras(default_tool_dir(os.environ, home), "pkg") == ()
