from agent_tools.cli_route_launch import intake_str


def test_a_block_list_value_names_nothing():
    assert intake_str({"epic": ["a", "b"]}, "epic") == ""
