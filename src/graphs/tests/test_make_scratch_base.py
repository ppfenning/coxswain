"""`make_scratch` cuts its tree at the phase base it is given, not at the checkout's HEAD, and refuses a tree that is not there."""

from __future__ import annotations

from pathlib import Path

import pytest

from runner.claude_scratch import drop_scratch, make_scratch, scratch_base_fault
from runner.protocol import RunnerError


@pytest.fixture
def repo_with_a_branch_ahead(tmp_path: Path, repo_git, repo_commit) -> tuple[Path, str, str]:
    """A repository whose HEAD is main; `phase` is one commit ahead, holding a file main lacks: (repo, main head, phase head)."""
    repo = tmp_path / "shared"
    repo.mkdir()
    repo_git(repo, "init", "-q", "-b", "main")
    main_head = repo_commit(repo, "a.txt", "main")
    repo_git(repo, "checkout", "-q", "-b", "phase")
    phase_head = repo_commit(repo, "only_on_phase.txt", "phase")
    repo_git(repo, "checkout", "-q", "main")
    return repo, main_head, phase_head


def test_a_scratch_cut_from_a_base_on_another_branch_is_at_the_base(repo_with_a_branch_ahead, repo_git) -> None:
    repo, main_head, phase_head = repo_with_a_branch_ahead
    parent, scratch = make_scratch(repo, "build", base=phase_head)
    try:
        assert repo_git(scratch, "rev-parse", "HEAD") == phase_head != main_head
        assert (scratch / "only_on_phase.txt").exists()
    finally:
        drop_scratch(repo, parent, scratch)


def test_a_scratch_cut_without_a_base_is_at_head(repo_with_a_branch_ahead, repo_git) -> None:
    repo, main_head, _ = repo_with_a_branch_ahead
    parent, scratch = make_scratch(repo, "build")
    try:
        assert repo_git(scratch, "rev-parse", "HEAD") == main_head
        assert not (scratch / "only_on_phase.txt").exists()
    finally:
        drop_scratch(repo, parent, scratch)


def test_a_base_that_is_not_a_commit_is_refused_and_leaves_no_worktree(repo_with_a_branch_ahead, repo_git) -> None:
    repo, _, _ = repo_with_a_branch_ahead
    with pytest.raises(RunnerError, match="could not create a scratch worktree"):
        make_scratch(repo, "build", base="0" * 40)
    assert repo_git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_a_tree_whose_head_is_not_the_base_string_is_refused_naming_both(repo_with_a_branch_ahead, repo_git) -> None:
    """A base is a full commit id; a branch name resolves, but its tree HEAD is not that string, so it is refused."""
    repo, _, phase_head = repo_with_a_branch_ahead
    with pytest.raises(RunnerError, match=f"is at {phase_head}, the phase base is phase"):
        make_scratch(repo, "build", base="phase")
    assert repo_git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_a_scratch_not_at_the_base_names_both_commits() -> None:
    assert scratch_base_fault("a" * 40, "a" * 40) is None
    message = scratch_base_fault("a" * 40, "b" * 40)
    assert message is not None and "a" * 40 in message and "b" * 40 in message
