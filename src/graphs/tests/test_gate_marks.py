"""Waiter marks: the name format, and the marks a lane leaves while it waits for the gate lock."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

from harness.check_gate import _LOCK_NAME, repo_gate_lock
from harness.gate_marks import MARKS_DIR, enter_wait, leave_wait, mark_name, parse_mark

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


def test_mark_name_joins_pid_and_thread_id():
    assert mark_name(12, 34) == "12-34"


@pytest.mark.parametrize("name,expected", [("12-34", (12, 34)), ("0-0", (0, 0)), ("7-9", (7, 9))])
def test_parse_mark_reads_a_mark_name(name, expected):
    assert parse_mark(name) == expected


@pytest.mark.parametrize("name", ["", "12", "a-b", "1-2-3", "-5", "5-", "1-x", "+1-2", "1_0-2", "1.5-2"])
def test_parse_mark_refuses_a_name_that_does_not_fit(name):
    assert parse_mark(name) is None


def test_parse_mark_inverts_mark_name():
    assert parse_mark(mark_name(7, 140234)) == (7, 140234)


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


def test_a_lane_whose_wait_raises_leaves_no_mark(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / ".git" / _LOCK_NAME).mkdir()
    with pytest.raises(OSError), repo_gate_lock(repo):
        pytest.fail("the lock file is a directory, so the lock must not be taken")
    assert _marks(repo) == []
