import argparse
import json

import pytest

from agent_tools import cli_route_sync, route, route_sync, route_sync_gh


class _Result:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def _args(profile, project=None):
    return argparse.Namespace(project=project, dry_run=False, profile=str(profile))


def _profile(tmp_path, text):
    path = tmp_path / "profile.yaml"
    path.write_text(text)
    return path


def _item(state="ready"):
    return route_sync.Item(id="task1", title="Do the thing", body="body", repo="org-a/widgets", state=state,
                           phase="build", run="", cost_usd=0.0, gate="", issue="5")


_FIELDS = {"fields": [{"name": "State", "id": "PVTSSF_1", "options": [
    {"id": "OPT_queued", "name": "Queued"}, {"id": "OPT_ready", "name": "Ready"}]}]}


def _fake_run(calls):
    def run(argv, **kw):
        calls.append(argv)
        if argv[:3] == ["gh", "project", "view"]:
            return _Result(stdout=json.dumps({"id": "PVT_1"}))
        if argv[:3] == ["gh", "project", "field-list"]:
            return _Result(stdout=json.dumps(_FIELDS))
        if argv[:3] == ["gh", "project", "item-add"]:
            return _Result(stdout=json.dumps({"id": "PVTI_5"}))
        return _Result(stdout="{}")
    return run


def _board_steps(item, project_items):
    steps = route_sync.plan([item], {"5": {"title": item.title, "body": item.body, "state": "OPEN"}},
                            project_items, "github-projects")
    return [s for s in steps if s["kind"] == "project_add" or s.get("field") == "State"]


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


def test_a_configured_board_gets_an_item_add_for_an_issue_not_on_it(tmp_path):
    profile = _profile(tmp_path, "tracker_project: org-a/7\n")
    project, rc = cli_route_sync._resolve_sync_project(_args(profile), [], tmp_path / "sidecar")
    assert rc is None
    steps = _board_steps(_item(), {})
    assert [s["kind"] for s in steps] == ["project_add", "project_set"]
    calls = []
    log = route_sync_gh.execute(steps, _fake_run(calls), project, tmp_path, [_item()])
    assert [(kind, ok) for kind, ok, _ in log] == [("project_add", True), ("project_set", True)]
    assert calls[0] == ["gh", "project", "view", "7", "--owner", "org-a", "--format", "json"]
    assert calls[2] == ["gh", "project", "item-add", "7", "--owner", "org-a", "--url",
                        "https://github.com/org-a/widgets/issues/5", "--format", "json"]
    assert calls[3] == ["gh", "api", "graphql", "-f", f"query={route_sync_gh._STATE_MUTATION}",
                        "-f", "project=PVT_1", "-f", "item=PVTI_5", "-f", "field=PVTSSF_1", "-f", "option=OPT_ready"]


def test_a_configured_board_gets_a_state_edit_when_the_items_state_changes(tmp_path):
    profile = _profile(tmp_path, "tracker_project: org-a/7\n")
    project, _ = cli_route_sync._resolve_sync_project(_args(profile), [], tmp_path / "sidecar")
    steps = _board_steps(_item("ready"), {"5": {"State": "Queued"}})
    assert [(s["kind"], s["value"]) for s in steps] == [("project_set", "Ready")]
    calls = []
    log = route_sync_gh.execute(steps, _fake_run(calls), project, tmp_path, [_item()], {"5": "PVTI_5"})
    assert [(kind, ok) for kind, ok, _ in log] == [("project_set", True)]
    assert not any(c[:3] == ["gh", "project", "item-add"] for c in calls)
    assert calls[-1] == ["gh", "api", "graphql", "-f", f"query={route_sync_gh._STATE_MUTATION}",
                         "-f", "project=PVT_1", "-f", "item=PVTI_5", "-f", "field=PVTSSF_1", "-f", "option=OPT_ready"]
