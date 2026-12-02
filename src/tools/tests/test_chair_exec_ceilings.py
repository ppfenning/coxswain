import pytest

from agent_tools.chair_exec import argv_for

_LAUNCHES = ("launch_epic", "relaunch", "retry", "rescue", "launch_decompose")
_TIER, _EFFORT = "--tier-ceiling", "--effort-ceiling"


def _argv(kind, **keys):
    action = {"kind": kind, "initiative": "init-1", "task_id": "t1", "intake_ids": ["i1"], **keys}
    argv = argv_for(action, "init-1")
    assert argv is not None
    return argv


def _pair(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None


@pytest.mark.parametrize("kind", _LAUNCHES)
def test_both_ceilings_follow_their_flags(kind):
    argv = _argv(kind, tier_ceiling="cheap", effort_ceiling="low")
    assert _pair(argv, _TIER) == "cheap"
    assert _pair(argv, _EFFORT) == "low"


@pytest.mark.parametrize("kind", _LAUNCHES)
def test_no_ceiling_keys_give_the_argv_without_the_flags(kind):
    argv = _argv(kind)
    with_both = _argv(kind, tier_ceiling="cheap", effort_ceiling="low")
    stripped = [a for a in with_both if a not in (_TIER, _EFFORT, "cheap", "low")]
    assert argv == stripped
    assert _TIER not in argv and _EFFORT not in argv


@pytest.mark.parametrize("kind", _LAUNCHES)
def test_empty_ceiling_values_give_the_argv_without_the_flags(kind):
    assert _argv(kind, tier_ceiling="", effort_ceiling="") == _argv(kind)


@pytest.mark.parametrize("kind", _LAUNCHES)
def test_only_tier_ceiling_passes_only_the_tier_flag(kind):
    argv = _argv(kind, tier_ceiling="cheap")
    assert _pair(argv, _TIER) == "cheap"
    assert _EFFORT not in argv


@pytest.mark.parametrize("kind", _LAUNCHES)
def test_only_effort_ceiling_passes_only_the_effort_flag(kind):
    argv = _argv(kind, effort_ceiling="low")
    assert _pair(argv, _EFFORT) == "low"
    assert _TIER not in argv


@pytest.mark.parametrize(
    "action",
    [
        {"kind": "land", "run": "r1", "task_id": "t1", "repo": "repo-a"},
        {"kind": "land_phase", "run": "r1", "phase": "p1", "repo": "repo-a"},
        {"kind": "fetch", "run": "r1"},
        {"kind": "pull"},
    ],
)
def test_land_fetch_and_pull_argv_ignore_the_ceiling_keys(action):
    stamped = {**action, "tier_ceiling": "cheap", "effort_ceiling": "low"}
    assert argv_for(stamped) == argv_for(action)
    assert _TIER not in argv_for(stamped)
