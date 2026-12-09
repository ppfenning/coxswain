from agent_tools.cli_route_launch import intake_str


def test_a_string_the_intake_names_comes_back_as_it_is():
    assert intake_str({"target_branch": "release/x"}, "target_branch") == "release/x"


def test_a_key_the_intake_leaves_out_is_empty():
    assert intake_str({"title": "Idea"}, "epic") == ""


def test_a_block_list_value_names_nothing():
    assert intake_str({"epic": ["a", "b"]}, "epic") == ""
