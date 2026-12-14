"""The build scratch is cut at a stated base, and a scratch that lands on any other commit is refused."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from runner.claude_code_runner import ClaudeCodeRunner, scratch_base_fault
from runner.protocol import RunnerError

PROFILE = {"tiers": {"cheap": "m-cheap", "standard": "m-std", "deep": "m-deep"}}
BASE = "a" * 40
OTHER = "b" * 40


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real repository: main holds a.txt, a side branch adds side.txt, and HEAD is back on main."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "a")
    _git(path, "checkout", "-q", "-b", "side")
    (path / "side.txt").write_text("side\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "side")
    _git(path, "checkout", "-q", "main")
    return path


def test_no_base_or_an_equal_base_is_no_fault() -> None:
    assert scratch_base_fault(None, BASE) is None
    assert scratch_base_fault(BASE, BASE) is None


def test_a_different_base_names_both_commits_in_full() -> None:
    fault = scratch_base_fault(BASE, OTHER)
    assert fault is not None
    assert fault.startswith("scratch_base_mismatch")
    assert BASE in fault
    assert OTHER in fault
    assert "\n" not in fault


def test_a_scratch_cut_at_a_side_branch_commit_holds_its_files_while_head_is_on_main(repo: Path) -> None:
    side = _git(repo, "rev-parse", "side")
    runner = ClaudeCodeRunner(PROFILE, repo_dir=repo)
    assert runner.scratch_base is None
    runner.scratch_base = side
    parent, scratch = runner._make_scratch("build")
    try:
        assert (scratch / "side.txt").is_file()
        assert _git(scratch, "rev-parse", "HEAD") == side
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    finally:
        runner._drop_scratch(parent, scratch)
    assert not parent.exists()


def test_a_scratch_with_no_base_is_cut_at_head(repo: Path) -> None:
    runner = ClaudeCodeRunner(PROFILE, repo_dir=repo)
    parent, scratch = runner._make_scratch("build")
    try:
        assert not (scratch / "side.txt").exists()
        assert _git(scratch, "rev-parse", "HEAD") == _git(repo, "rev-parse", "HEAD")
    finally:
        runner._drop_scratch(parent, scratch)


def test_a_scratch_whose_head_differs_from_the_stated_base_is_refused_and_removed(repo: Path) -> None:
    """An abbreviated sha resolves for the add, but HEAD reads back in full, so the two strings differ."""
    side = _git(repo, "rev-parse", "side")
    short = side[:10]
    runner = ClaudeCodeRunner(PROFILE, repo_dir=repo)
    runner.scratch_base = short
    with pytest.raises(RunnerError) as err:
        runner._make_scratch("build")
    text = str(err.value)
    assert text.startswith("scratch_base_mismatch")
    assert short in text
    assert side in text
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
