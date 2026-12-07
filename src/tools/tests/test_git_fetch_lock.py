"""The serialised routing fetch: the ref-lock decision on literal text, the lock and retry against real throwaway repos."""

from __future__ import annotations

import fcntl
import subprocess
import threading
from pathlib import Path

import pytest

from agent_tools import base_branch, git_fetch_lock

IDENTITY = ["-c", "user.name=Test Author", "-c", "user.email=author@example.test"]
REF_LOCK = "error: cannot lock ref 'refs/remotes/origin/main': is at abc but expected def"


@pytest.fixture(autouse=True)
def empty_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *IDENTITY, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def clone_with_origin(tmp_path: Path) -> Path:
    """A clone of a bare remote holding one commit on main."""
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    (seed / "a.txt").write_text("a")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-q", "-m", "first")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(remote)], check=True, capture_output=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, capture_output=True)
    return clone


def test_ref_lock_text_is_told_from_other_failures() -> None:
    assert git_fetch_lock.is_ref_lock_failure(REF_LOCK)
    assert git_fetch_lock.is_ref_lock_failure("fatal: Cannot lock ref 'x'")
    assert not git_fetch_lock.is_ref_lock_failure("fatal: could not read from remote repository")
    assert not git_fetch_lock.is_ref_lock_failure("")
    assert not git_fetch_lock.is_ref_lock_failure("From origin\n * branch main -> FETCH_HEAD")


def test_backoff_grows_by_literal_steps() -> None:
    assert [git_fetch_lock.backoff_seconds(n) for n in (1, 2, 3)] == [0.2, 0.4, 0.8]


def test_two_concurrent_fetches_of_one_checkout_both_succeed(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    results: list[tuple[int, str]] = []
    threads = [
        threading.Thread(target=lambda: results.append(git_fetch_lock.fetch_origin(str(clone), base_branch.run_git)))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert [code for code, _ in results] == [0, 0]
    assert (clone / ".git" / git_fetch_lock.LOCK_NAME).exists()


def test_a_held_lock_makes_the_caller_wait_then_succeed(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    results: list[tuple[int, str]] = []
    thread = threading.Thread(target=lambda: results.append(git_fetch_lock.fetch_origin(str(clone), base_branch.run_git)))
    with (clone / ".git" / git_fetch_lock.LOCK_NAME).open("a") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive()
        assert results == []
        fcntl.flock(held.fileno(), fcntl.LOCK_UN)
    thread.join(timeout=60)
    assert [code for code, _ in results] == [0]


def test_a_ref_lock_failure_is_retried_then_returned_unchanged(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    fetches: list[list[str]] = []
    sleeps: list[float] = []

    def run(argv: list[str]) -> tuple[int, str]:
        if argv[3:] == ["fetch", "origin"]:
            fetches.append(argv)
            return 1, REF_LOCK
        return base_branch.run_git(argv)

    assert git_fetch_lock.fetch_origin(str(clone), run, sleeps.append) == (1, REF_LOCK)
    assert len(fetches) == 4
    assert sleeps == [0.2, 0.4, 0.8]


def test_a_ref_lock_failure_that_clears_returns_success(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    answers = [(1, REF_LOCK), (0, "")]

    def run(argv: list[str]) -> tuple[int, str]:
        return answers.pop(0) if argv[3:] == ["fetch", "origin"] else base_branch.run_git(argv)

    assert git_fetch_lock.fetch_origin(str(clone), run, lambda _: None) == (0, "")


def test_another_failure_is_not_retried(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    sleeps: list[float] = []

    def run(argv: list[str]) -> tuple[int, str]:
        return (128, "fatal: unreachable") if argv[3:] == ["fetch", "origin"] else base_branch.run_git(argv)

    assert git_fetch_lock.fetch_origin(str(clone), run, sleeps.append) == (128, "fatal: unreachable")
    assert sleeps == []


def test_base_ref_with_an_origin_fetches_through_the_lock(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    assert base_branch.base_ref(str(clone), "main") == "origin/main"
    assert (clone / ".git" / git_fetch_lock.LOCK_NAME).exists()


def test_base_ref_with_no_origin_returns_the_bare_name_and_takes_no_lock(tmp_path: Path) -> None:
    repo = tmp_path / "lone"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    assert base_branch.base_ref(str(repo), "main") == "main"
    assert not (repo / ".git" / git_fetch_lock.LOCK_NAME).exists()
