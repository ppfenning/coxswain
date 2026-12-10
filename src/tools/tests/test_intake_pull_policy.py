"""`resolve_pull_policy`: the team cartridge's `intake.pull` and `intake.pull_label` as the chair reads them."""

from agent_tools.intake_pull_policy import OFF, ON, PullPolicy, resolve_pull_policy


def test_a_cartridge_that_could_not_be_resolved_pulls_nothing():
    assert resolve_pull_policy({}, "cartridge t cannot be resolved: CartridgeError: bad") == OFF
    assert resolve_pull_policy({"intake": {"pull": "on"}}, "cartridge t cannot be resolved: x") == OFF


def test_no_intake_key_or_no_cartridge_at_all_is_on():
    assert resolve_pull_policy({"team": "t"}, None) == ON
    assert resolve_pull_policy({}, None) == ON


def test_the_older_list_of_intake_sources_is_on():
    assert resolve_pull_policy({"intake": ["local", "example-team"]}, None) == ON


def test_an_intake_mapping_without_pull_is_on():
    assert resolve_pull_policy({"intake": {}}, None) == ON


def test_off_and_on_read_as_themselves():
    assert resolve_pull_policy({"intake": {"pull": "off"}}, None) == OFF
    assert resolve_pull_policy({"intake": {"pull": "on"}}, None) == ON


def test_explicit_carries_its_label():
    assert resolve_pull_policy({"intake": {"pull": "explicit", "pull_label": "coxswain"}}, None) == PullPolicy(
        "explicit", "coxswain"
    )


def test_explicit_with_a_blank_or_missing_or_non_string_label_is_off():
    assert resolve_pull_policy({"intake": {"pull": "explicit", "pull_label": "  "}}, None) == OFF
    assert resolve_pull_policy({"intake": {"pull": "explicit"}}, None) == OFF
    assert resolve_pull_policy({"intake": {"pull": "explicit", "pull_label": 7}}, None) == OFF


def test_an_unknown_mode_is_off():
    assert resolve_pull_policy({"intake": {"pull": "sometimes"}}, None) == OFF
    assert resolve_pull_policy({"intake": {"pull": True}}, None) == OFF
