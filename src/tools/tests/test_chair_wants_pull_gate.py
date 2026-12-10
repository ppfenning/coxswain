from agent_tools.chair_exec_land import argv_for
from agent_tools.chair_plan_fill import _wants_pull, pull_action
from agent_tools.chair_report import would_items
from agent_tools.chair_types import ActionKind, Facts
from agent_tools.intake_pull_policy import OFF, ON, PullPolicy

EXPLICIT = PullPolicy("explicit", "coxswain")


def _pullable(**over) -> Facts:
    """Facts that make every condition of _wants_pull other than the pull age true."""
    base = {
        "initiatives": [],
        "intake": [],
        "work_store_ready": False,
        "sources_configured": True,
    }
    return {**base, **over}


def test_without_a_pull_age_fact_a_pull_is_wanted():
    assert _wants_pull(_pullable(), 1, ON) is True


def test_a_pull_younger_than_ten_minutes_is_not_repeated():
    assert _wants_pull(_pullable(pull_age_s=599), 1, ON) is False


def test_a_pull_of_exactly_ten_minutes_is_repeated():
    assert _wants_pull(_pullable(pull_age_s=600), 1, ON) is True


def test_a_none_pull_age_wants_a_pull():
    assert _wants_pull(_pullable(pull_age_s=None), 1, ON) is True


# -- the cartridge's intake.pull ----------------------------------------------------------------------------------


def test_under_off_no_pull_is_wanted_even_with_sources_configured():
    assert _wants_pull(_pullable(), 1, OFF) is False


def test_under_on_a_pull_is_wanted():
    assert _wants_pull(_pullable(), 1, ON) is True


def test_under_explicit_with_a_label_a_pull_is_wanted():
    assert _wants_pull(_pullable(), 1, EXPLICIT) is True


def test_under_explicit_without_sources_configured_no_pull_is_wanted():
    assert _wants_pull(_pullable(sources_configured=False), 1, EXPLICIT) is False


def test_under_explicit_the_pull_action_names_the_label_and_passes_it_to_route_pull():
    action = pull_action(EXPLICIT)
    assert action == {"kind": ActionKind.PULL, "pull_label": "coxswain"}
    assert argv_for(action) == ["cox", "route", "pull", "--label", "coxswain"]


def test_under_on_the_pull_action_is_the_bare_route_pull():
    action = pull_action(ON)
    assert action == {"kind": ActionKind.PULL}
    assert argv_for(action) == ["cox", "route", "pull"]


def test_a_dry_run_names_the_label_of_an_explicit_pull_and_none_for_a_bare_one():
    results = [
        {"action": pull_action(EXPLICIT), "status": "dry_run", "reason": ""},
        {"action": pull_action(ON), "status": "dry_run", "reason": ""},
    ]
    assert would_items(results) == ["pull:coxswain", "pull:?"]
