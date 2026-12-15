import argparse

import pytest

from agent_tools import cli_route_sync, route, route_sync


def _args(profile, project=None):
    return argparse.Namespace(project=project, dry_run=False, profile=str(profile))


def _profile(tmp_path, text):
    path = tmp_path / "profile.yaml"
    path.write_text(text)
    return path


def test_resolve_project_prefers_the_cartridge_then_the_profile_then_none():
    assert route_sync.resolve_project("org-a/7", {"policy": {"tracker_project": "org-a/9"}}) == "org-a/9"
    assert route_sync.resolve_project("org-a/7", {"policy": {}}) == "org-a/7"
    assert route_sync.resolve_project(None, {"policy": {"tracker_project": "org-a/9"}}) == "org-a/9"
    assert route_sync.resolve_project(None, {}) is None


@pytest.mark.parametrize("value", ["org-a", "org-a/x", "a/b/3", "/3", "org-a/"])
def test_resolve_project_rejects_a_value_that_is_not_org_slash_number(value):
    with pytest.raises(ValueError, match="tracker_project"):
        route_sync.resolve_project(value, {})
    with pytest.raises(ValueError, match="tracker_project"):
        route_sync.resolve_project(None, {"policy": {"tracker_project": value}})


def test_the_profile_reads_tracker_project_and_names_the_line_of_a_bad_one():
    assert route.parse_profile("team: a\ntracker_project: org-a/7\n")["tracker_project"] == "org-a/7"
    with pytest.raises(route.ProfileError, match=r"line 2: tracker_project: org-a/x"):
        route.parse_profile("team: a\ntracker_project: org-a/x\n")


def test_a_configured_project_is_used_and_never_created_or_cached(tmp_path):
    profile = _profile(tmp_path, "tracker_project: org-a/7\n")
    state_path = tmp_path / "profile.yaml.route-sync-project"
    assert cli_route_sync._resolve_sync_project(_args(profile), [], state_path) == ("org-a/7", None)
    assert not state_path.exists()


def test_the_project_flag_beats_the_configured_project_which_beats_the_sidecar(tmp_path):
    profile = _profile(tmp_path, "tracker_project: org-a/7\n")
    state_path = tmp_path / "profile.yaml.route-sync-project"
    assert cli_route_sync._resolve_sync_project(_args(profile, "org-a/3"), [], state_path) == ("org-a/3", None)
    state_path.write_text("org-a/5\n")
    assert cli_route_sync._resolve_sync_project(_args(profile), [], state_path) == ("org-a/7", None)


def test_without_tracker_project_the_cached_sidecar_is_used_as_before(tmp_path):
    profile = _profile(tmp_path, "team: a\n")
    state_path = tmp_path / "profile.yaml.route-sync-project"
    state_path.write_text("org-a/5\n")
    assert cli_route_sync._resolve_sync_project(_args(profile), [], state_path) == ("org-a/5", None)


def test_a_bad_configured_project_exits_2_with_the_reason(tmp_path, capsys):
    profile = _profile(tmp_path, "tracker_project: org-a/x\n")
    state_path = tmp_path / "profile.yaml.route-sync-project"
    assert cli_route_sync._resolve_sync_project(_args(profile), [], state_path) == (None, 2)
    assert "tracker_project" in capsys.readouterr().out
    assert not state_path.exists()
