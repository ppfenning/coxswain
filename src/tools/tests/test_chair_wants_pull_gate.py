from agent_tools.chair_exec_land import argv_for
from agent_tools.chair_plan_fill import _wants_pull, pull_action
from agent_tools.chair_report import would_items
from agent_tools.chair_types import ActionKind, Facts
from agent_tools.intake_pull_policy import PullPolicy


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
    assert _wants_pull(_pullable(), 1) is True


def test_a_pull_younger_than_ten_minutes_is_not_repeated():
    assert _wants_pull(_pullable(pull_age_s=599), 1) is False


def test_a_pull_of_exactly_ten_minutes_is_repeated():
    assert _wants_pull(_pullable(pull_age_s=600), 1) is True


def test_a_none_pull_age_wants_a_pull():
    assert _wants_pull(_pullable(pull_age_s=None), 1) is True


# -- the cartridge's intake.pull ----------------------------------------------------------------------------------


def test_under_off_no_pull_is_wanted_even_with_sources_configured():
    assert _wants_pull(_pullable(pull_policy=PullPolicy("off")), 1) is False


def test_under_on_a_pull_is_wanted():
    assert _wants_pull(_pullable(pull_policy=PullPolicy("on")), 1) is True


def test_under_explicit_with_a_label_a_pull_is_wanted():
    assert _wants_pull(_pullable(pull_policy=PullPolicy("explicit", "coxswain")), 1) is True


def test_under_explicit_without_a_label_no_pull_is_wanted():
    assert _wants_pull(_pullable(pull_policy=PullPolicy("explicit")), 1) is False


def test_under_explicit_without_sources_configured_no_pull_is_wanted():
    facts = _pullable(pull_policy=PullPolicy("explicit", "coxswain"), sources_configured=False)
    assert _wants_pull(facts, 1) is False


def test_under_explicit_the_pull_action_names_the_label_and_passes_it_to_route_pull():
    action = pull_action(PullPolicy("explicit", "coxswain"))
    assert action == {"kind": ActionKind.PULL, "pull_label": "coxswain"}
    assert argv_for(action) == ["cox", "route", "pull", "--label", "coxswain"]


def test_under_on_the_pull_action_is_the_bare_route_pull():
    action = pull_action(PullPolicy("on"))
    assert action == {"kind": ActionKind.PULL}
    assert argv_for(action) == ["cox", "route", "pull"]


def test_a_dry_run_names_the_label_of_an_explicit_pull_and_none_for_a_bare_one():
    results = [
        {"action": pull_action(PullPolicy("explicit", "coxswain")), "status": "dry_run", "reason": ""},
        {"action": pull_action(PullPolicy("on")), "status": "dry_run", "reason": ""},
    ]
    assert would_items(results) == ["pull:coxswain", "pull:?"]
