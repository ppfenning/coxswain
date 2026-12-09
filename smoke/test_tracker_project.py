"""The configured board and the pull request's issue line, through the installed `cox` and a fake `gh` first on PATH.

The fake `gh` is the one `test_route_sync_project` and `test_lander_push` already use: it logs every argv it receives
and answers the issue and project calls with canned JSON. Three cases:

- **A configured board.** With `tracker_project: org-a/7`, `cox route sync` adds the item to project 7 for owner `org-a`
  and edits its State column again when the item's state changes between two runs.
- **A narrowed scope.** A land under `tracker_scope: initiatives` opens a pull request whose `--body` argument carries the
  `Closes #n` line for the issue the sync created.
- **No tracker.** With neither `tracker` nor `tracker_project`, no project call is made and the body names no issue.
"""

import json
import re
from dataclasses import replace

from smoke import plan
from smoke.test_lander_lanes import _in_flight, _profile_with_cartridge, _repository
from smoke.test_lander_push import _on_github
from smoke.test_route_sync_project import FAKE_GH, FIELDS


def _append_profile(sandbox, text: str) -> None:
    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + text, encoding="utf-8")


def _state_sets(calls: list[str], option: str) -> list[str]:
    return [c for c in calls if c.startswith("api graphql") and re.search(r"field=F_STATE\b", c) and re.search(rf"option={option}\b", c)]


def test_route_sync_adds_the_item_to_the_configured_board_and_edits_state_when_it_changes(sandbox, tmp_path):
    _append_profile(sandbox, "forge: github\ntracker: github-projects\ntracker_project: org-a/7\n")
    fakes = tmp_path / "fakebin"
    fakes.mkdir()
    log, count, fields = tmp_path / "gh.log", tmp_path / "gh.count", tmp_path / "gh.fields"
    fields.write_text(json.dumps(FIELDS), encoding="utf-8")
    (fakes / "gh").write_text(FAKE_GH.format(log=log, count=count, fields=fields), encoding="utf-8")
    (fakes / "gh").chmod(0o755)
    sandbox.write("work/ship/initiative.md", plan.work_item_text({"title": "Ship", "repo": "acme/app", "draft": "true"}, "An initiative."))
    task = {"id": "t1", "title": "First task", "phase": "p1", "repo": "acme/app"}
    sandbox.write("work/ship/p1/t1.md", plan.work_item_text({**task, "state": "ready"}, "Task body."))
    assert sandbox.cox("route", "import").returncode == 0
    with_gh = replace(sandbox, env={**sandbox.env, "PATH": f"{fakes}:{sandbox.env['PATH']}"})

    first = with_gh.cox("route", "sync")

    assert first.returncode == 0, first.stdout + first.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert any(c.startswith("project item-add 7 --owner org-a ") for c in calls), calls
    assert _state_sets(calls, "O_READY") and not _state_sets(calls, "O_RUNNING"), calls

    sandbox.write("work/ship/p1/t1.md", plan.work_item_text({**task, "state": "in_flight"}, "Task body."))
    assert sandbox.cox("route", "import").returncode == 0
    second = with_gh.cox("route", "sync")

    assert second.returncode == 0, second.stdout + second.stderr
    later = log.read_text(encoding="utf-8").splitlines()[len(calls):]
    assert _state_sets(later, "O_RUNNING"), later


def test_a_land_under_a_narrowed_tracker_scope_puts_the_synced_issue_in_the_pull_request_body(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")
    with_gh, log, body = _on_github(sandbox, tmp_path, repo, origin, tracker=True)
    _append_profile(sandbox, "tracker_scope: initiatives\n")

    done = with_gh.cox("lander", "once")

    assert done.returncode == 0 and "opened the pull request for ship" in done.stdout, done.stdout + done.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    text = body.read_text(encoding="utf-8")
    assert len([c for c in calls if c.startswith("issue create ")]) == 1, calls
    assert re.search(r"^Closes #41$", text, re.M), text
    assert any(c.startswith("project item-add 7 --owner org-a ") for c in calls), calls


def test_with_no_tracker_and_no_board_no_project_call_is_made_and_the_body_names_no_issue(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")
    with_gh, log, body = _on_github(sandbox, tmp_path, repo, origin, tracker=False)

    done = with_gh.cox("lander", "once")

    assert done.returncode == 0 and "opened the pull request for ship" in done.stdout, done.stdout + done.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    text = body.read_text(encoding="utf-8")
    assert not [c for c in calls if c.startswith("project ")], calls
    assert "Closes #" not in text and "Part of #" not in text, text
