"""Waiter marks: the name format, and the marks a lane leaves while it waits for the gate lock."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from harness.check_gate import _LOCK_NAME, gate_queue, repo_gate_lock
from harness.gate_marks import MARKS_DIR, enter_wait, leave_wait, parse_mark, should_claim_here

WAIT = 10


def _repo(path: Path) -> Path:
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path


def _marks(repo: Path) -> list[str]:
    marks = (repo / ".git").resolve() / MARKS_DIR
    return sorted(p.name for p in marks.iterdir()) if marks.is_dir() else []


def _until(predicate) -> bool:
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_parse_mark_reads_a_mark_name():
    assert parse_mark("12-34") == (12, 34)


@pytest.mark.parametrize("name", ["", "12", "1-2-3", "1-x", "+1-2", "1_0-2"])
def test_parse_mark_refuses_a_name_that_does_not_fit(name):
    assert parse_mark(name) is None


@pytest.mark.parametrize("holder,waiters,needs,expected", [
    (True, 2, True, False),
    (True, 0, True, True),
    (False, 2, True, True),
    (True, 2, False, True),
])
def test_should_claim_here_declines_only_a_busy_lock_with_waiters_the_phase_needs(holder, waiters, needs, expected):
    assert should_claim_here(holder, waiters, needs) is expected


def test_enter_wait_creates_one_empty_mark(tmp_path):
    mark = enter_wait(tmp_path)
    assert mark.parent == tmp_path / MARKS_DIR
    assert parse_mark(mark.name) == (os.getpid(), threading.get_ident())
    assert mark.read_bytes() == b""


def test_leave_wait_removes_a_mark_twice_without_error_and_keeps_other_files(tmp_path):
    mark = enter_wait(tmp_path)
    other = mark.parent / "notes.txt"
    other.write_text("keep")
    leave_wait(mark)
    leave_wait(mark)
    assert not mark.exists()
    leave_wait(other)
    assert other.exists()


def test_a_blocked_lane_has_a_mark_until_it_holds_the_lock(tmp_path):
    repo = _repo(tmp_path / "repo")
    holding = threading.Event()
    release = threading.Event()
    second_in = threading.Event()
    second_release = threading.Event()
    second_ident: list[int] = []

    def first():
        with repo_gate_lock(repo):
            holding.set()
            release.wait(WAIT)

    def second():
        second_ident.append(threading.get_ident())
        with repo_gate_lock(repo):
            second_in.set()
            second_release.wait(WAIT)

    t1 = threading.Thread(target=first)
    t1.start()
    assert holding.wait(WAIT)
    assert _marks(repo) == []
    t2 = threading.Thread(target=second)
    t2.start()
    assert _until(lambda: len(_marks(repo)) == 1)
    assert [parse_mark(n) for n in _marks(repo)] == [(os.getpid(), second_ident[0])]
    assert not second_in.is_set()
    release.set()
    assert second_in.wait(WAIT)
    assert _marks(repo) == []
    second_release.set()
    t1.join(WAIT)
    t2.join(WAIT)
    assert _marks(repo) == []


def test_gate_queue_counts_the_held_lock_and_one_live_waiter_then_nothing(tmp_path):
    repo = _repo(tmp_path / "repo")
    assert gate_queue(repo) == (False, 0)
    holding, release, second_in = threading.Event(), threading.Event(), threading.Event()

    def first():
        with repo_gate_lock(repo):
            holding.set()
            release.wait(WAIT)

    def second():
        with repo_gate_lock(repo):
            second_in.set()

    t1 = threading.Thread(target=first)
    t1.start()
    assert holding.wait(WAIT)
    assert gate_queue(repo) == (True, 0)
    t2 = threading.Thread(target=second)
    t2.start()
    assert _until(lambda: gate_queue(repo) == (True, 1))
    release.set()
    assert second_in.wait(WAIT)
    t1.join(WAIT)
    t2.join(WAIT)
    assert gate_queue(repo) == (False, 0)


def test_gate_queue_skips_a_mark_that_does_not_parse_and_a_mark_whose_process_is_gone(tmp_path):
    repo = _repo(tmp_path / "repo")
    child = subprocess.Popen(["true"])
    child.wait()
    marks = repo / ".git" / MARKS_DIR
    marks.mkdir()
    (marks / "notes.txt").touch()
    (marks / f"{child.pid}-1").touch()
    (marks / f"{os.getpid()}-1").touch()
    assert gate_queue(repo) == (False, 1)


def test_a_lane_whose_wait_raises_leaves_no_mark(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / ".git" / _LOCK_NAME).mkdir()
    with pytest.raises(OSError), repo_gate_lock(repo):
        pytest.fail("the lock file is a directory, so the lock must not be taken")
    assert _marks(repo) == []
