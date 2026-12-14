"""The repository a cap approval's cleanup intake names: the initiative's team repository, never the lane's clone."""

from __future__ import annotations

import pytest

from agent_tools.follow_up_intake import follow_up_intake_file
from harness.epic_fat_followup import fat_follow_up, team_repo

HOME = "/srv/people/demo"
WORKSPACE = f"{HOME}/repos/coxswain"
WORKTREES = f"{HOME}/.cache/coxswain/worktrees"
LANE_CLONE = f"{WORKTREES}/demo-initiative.p1-1/_repo"
FINDINGS = [{"kind": "fat", "charter_principle": "A8", "detail": "the docstring narrates the code", "file": "src/a.py"}]


@pytest.mark.parametrize(
    "origin",
    [
        "git@forge.example:team/app.git",
        "https://forge.example/team/app",
        "https://forge.example/team/app.git/",
        "/srv/git/app.git",
    ],
    ids=["scp", "https", "https-git-slash", "local-path"],
)
def test_a_lane_clone_maps_back_to_the_team_repository_in_the_tilde_form(origin: str) -> None:
    assert team_repo(LANE_CLONE, WORKTREES, origin, WORKSPACE, HOME) == "~/repos/app"


def test_a_context_already_on_the_team_repository_gives_the_same_tilde_form() -> None:
    assert team_repo(f"{HOME}/repos/app", WORKTREES, "git@forge.example:team/app.git", WORKSPACE, HOME) == "~/repos/app"


def test_a_team_repository_already_in_the_tilde_form_is_kept() -> None:
    assert team_repo("~/repos/app", WORKTREES, "", WORKSPACE, HOME) == "~/repos/app"


def test_a_repository_outside_home_stays_absolute() -> None:
    assert team_repo("/opt/app", WORKTREES, "", WORKSPACE, HOME) == "/opt/app"


def test_a_folder_named_like_the_lane_clone_outside_the_worktree_root_is_not_mapped() -> None:
    assert (
        team_repo(f"{HOME}/repos/_repo", WORKTREES, "git@forge.example:team/app.git", WORKSPACE, HOME)
        == "~/repos/_repo"
    )


def test_a_lane_clone_with_no_origin_names_no_repository() -> None:
    assert team_repo(LANE_CLONE, WORKTREES, "", WORKSPACE, HOME) == ""


def test_the_intake_filed_from_a_lane_clone_records_the_team_repository() -> None:
    repo = team_repo(LANE_CLONE, WORKTREES, "git@forge.example:team/app.git", WORKSPACE, HOME)
    follow_up = fat_follow_up("p1", "demo-initiative", repo, FINDINGS)
    assert follow_up is not None

    intake = follow_up_intake_file(follow_up, after="demo-initiative", date="2026-12-14", home=HOME)

    text = "\n".join(str(value) for value in intake.values())
    assert "repo: ~/repos/app" in text.splitlines()
    assert WORKTREES not in text
