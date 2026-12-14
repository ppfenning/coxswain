"""`make_scratch` cuts its tree at the phase base it is given, not at the checkout's HEAD, and refuses a tree that is not there."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from runner.claude_scratch import drop_scratch, make_scratch, scratch_base_fault
from runner.protocol import RunnerError

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": "/usr/bin:/bin:/usr/local/bin",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, name: str, message: str) -> str:
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo_with_a_branch_ahead(tmp_path: Path) -> tuple[Path, str, str]:
    """A repository whose HEAD is main; `phase` is one commit ahead, holding a file main lacks: (repo, main head, phase head)."""
    repo = tmp_path / "shared"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    main_head = _commit(repo, "a.txt", "main")
    _git(repo, "checkout", "-q", "-b", "phase")
    phase_head = _commit(repo, "only_on_phase.txt", "phase")
    _git(repo, "checkout", "-q", "main")
    return repo, main_head, phase_head


def test_a_scratch_cut_from_a_base_on_another_branch_is_at_the_base(repo_with_a_branch_ahead) -> None:
    repo, main_head, phase_head = repo_with_a_branch_ahead
    parent, scratch = make_scratch(repo, "build", base=phase_head)
    try:
        assert _git(scratch, "rev-parse", "HEAD") == phase_head != main_head
        assert (scratch / "only_on_phase.txt").exists()
    finally:
        drop_scratch(repo, parent, scratch)


def test_a_scratch_cut_without_a_base_is_at_head(repo_with_a_branch_ahead) -> None:
    repo, main_head, _ = repo_with_a_branch_ahead
    parent, scratch = make_scratch(repo, "build")
    try:
        assert _git(scratch, "rev-parse", "HEAD") == main_head
        assert not (scratch / "only_on_phase.txt").exists()
    finally:
        drop_scratch(repo, parent, scratch)


def test_a_base_that_is_not_a_commit_is_refused_and_leaves_no_worktree(repo_with_a_branch_ahead) -> None:
    repo, _, _ = repo_with_a_branch_ahead
    with pytest.raises(RunnerError, match="could not create a scratch worktree"):
        make_scratch(repo, "build", base="0" * 40)
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_a_tree_whose_head_is_not_the_base_string_is_refused_naming_both(repo_with_a_branch_ahead) -> None:
    """A base is a full commit id; a branch name resolves, but its tree HEAD is not that string, so it is refused."""
    repo, _, phase_head = repo_with_a_branch_ahead
    with pytest.raises(RunnerError, match=f"is at {phase_head}, the phase base is phase"):
        make_scratch(repo, "build", base="phase")
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_a_scratch_not_at_the_base_names_both_commits() -> None:
    assert scratch_base_fault("a" * 40, "a" * 40) is None
    message = scratch_base_fault("a" * 40, "b" * 40)
    assert message is not None and "a" * 40 in message and "b" * 40 in message
