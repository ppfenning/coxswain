"""The serialised routing fetch: the ref-lock decision on literal text, the lock and retry against real throwaway repos."""

from __future__ import annotations

import fcntl
import subprocess
import threading
from pathlib import Path

import pytest

from agent_tools import base_branch, git_fetch_lock
from harness import ref_lock_fault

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


def push_new_work(tmp_path: Path, branches: int) -> str:
    """Push a new commit on main and `branches` new branches to the bare remote from a second clone; the new main tip."""
    pusher = tmp_path / "pusher"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "remote.git"), str(pusher)], check=True, capture_output=True)
    (pusher / "b.txt").write_text("b")
    git(pusher, "add", "b.txt")
    git(pusher, "commit", "-q", "-m", "second")
    topics = [f"topic-{n}" for n in range(branches)]
    for topic in topics:
        git(pusher, "branch", topic)
    git(pusher, "push", "-q", "origin", "main", *topics)
    return git(pusher, "rev-parse", "HEAD")


def test_concurrent_fetches_of_one_checkout_that_must_update_refs_all_succeed(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    tip = push_new_work(tmp_path, branches=30)
    count = 6
    start = threading.Barrier(count)
    results: list[tuple[int, str]] = []

    def fetch() -> None:
        start.wait(timeout=30)
        results.append(git_fetch_lock.fetch_origin(str(clone), base_branch.run_git))

    threads = [threading.Thread(target=fetch) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert [code for code, _ in results] == [0] * count, results
    assert git(clone, "rev-parse", "refs/remotes/origin/main") == tip
    assert (clone / ".git" / git_fetch_lock.LOCK_NAME).exists()


def clone_behind_a_ref_lock(tmp_path: Path) -> tuple[Path, Path]:
    """A clone whose remote is ahead and whose origin/main ref is locked, so a fetch prints 'cannot lock ref'."""
    clone = clone_with_origin(tmp_path)
    push_new_work(tmp_path, branches=0)
    lock = clone / ".git" / "refs" / "remotes" / "origin" / "main.lock"
    lock.touch()
    return clone, lock


def test_a_persistent_ref_lock_is_retried_with_backoff_then_returned(tmp_path: Path) -> None:
    clone, _lock = clone_behind_a_ref_lock(tmp_path)
    sleeps: list[float] = []
    code, out = git_fetch_lock.fetch_origin(str(clone), base_branch.run_git, sleep=sleeps.append)
    assert code != 0, out
    assert git_fetch_lock.is_ref_lock_failure(out), out
    assert sleeps == [0.2, 0.4, 0.8]


def test_a_ref_lock_that_clears_during_the_backoff_lets_the_retry_succeed(tmp_path: Path) -> None:
    clone, lock = clone_behind_a_ref_lock(tmp_path)
    sleeps: list[float] = []

    def clear(wait: float) -> None:
        sleeps.append(wait)
        lock.unlink(missing_ok=True)

    code, out = git_fetch_lock.fetch_origin(str(clone), base_branch.run_git, sleep=clear)
    assert code == 0, out
    assert len(sleeps) == 1


def test_a_failure_that_is_not_a_ref_lock_is_not_retried(tmp_path: Path) -> None:
    clone = clone_with_origin(tmp_path)
    git(clone, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    sleeps: list[float] = []
    code, out = git_fetch_lock.fetch_origin(str(clone), base_branch.run_git, sleep=sleeps.append)
    assert code != 0, out
    assert sleeps == []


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


def test_next_wait_retries_only_a_failed_ref_lock_within_the_retry_budget() -> None:
    assert git_fetch_lock.next_wait(0, "", 1) is None
    assert git_fetch_lock.next_wait(0, REF_LOCK, 1) is None
    assert git_fetch_lock.next_wait(128, "fatal: unreachable", 1) is None
    assert git_fetch_lock.next_wait(1, REF_LOCK, 1) == 0.2
    assert git_fetch_lock.next_wait(1, REF_LOCK, 3) == 0.8
    assert git_fetch_lock.next_wait(1, REF_LOCK, 4) is None


def test_the_ref_lock_line_survives_a_long_preamble_in_a_fetch_failure_detail() -> None:
    preamble = "From a-remote\n" + "".join(f" * [new branch]      topic-{n} -> origin/topic-{n}\n" for n in range(10))
    detail = base_branch.fetch_failure_detail(preamble + REF_LOCK + "\n")
    assert detail == REF_LOCK
    assert ref_lock_fault.is_ref_lock_fault(f"routing: git fetch origin in a-repo exited 1: {detail}")
    assert base_branch.fetch_failure_detail("fatal: " + "x" * 300) == ("fatal: " + "x" * 300)[:120]
    assert base_branch.fetch_failure_detail("  fatal: unreachable \n") == "fatal: unreachable"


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


def test_git_2_53_reports_the_same_race_as_a_ref_that_already_exists():
    assert git_fetch_lock.is_ref_lock_failure(
        "error: fetching ref refs/remotes/origin/main failed: reference already exists\n")
    assert not git_fetch_lock.is_ref_lock_failure("fatal: reference already exists\n")
    assert not git_fetch_lock.is_ref_lock_failure("fatal: could not read from remote repository\n")
