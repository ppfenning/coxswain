"""A patch read for review keeps its trailing blank context lines, so a last hunk that ends in them still parses.

`git_in` strips its output, which is right for a sha or a branch name but cut the last hunk of every review patch whose
change ended just before a blank line: three phases were quarantined "the patch was cut off at <last file> hunk N"
on 2026-12-01 for diffs that were whole.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from graphs.delivery.lifecycle_patch import patch_parses
from harness.epic_context import git_in, git_raw
from harness.phase_lane import review_diff


def _repo(tmp_path: Path) -> tuple[Path, str, str]:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (tmp_path / "z.py").write_text("def a():\n    return 1\n\n\ndef b():\n    return 2\n\n\n\n\ndef c():\n    return 3\n")
    git("add", "z.py")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    # Change the body of b(): the hunk's three trailing context lines are blank, as in the quarantined phases.
    (tmp_path / "z.py").write_text("def a():\n    return 1\n\n\ndef b():\n    return 20\n\n\n\n\ndef c():\n    return 3\n")
    git("commit", "-q", "-am", "tip")
    return tmp_path, base, git("rev-parse", "HEAD")


def test_the_review_diff_keeps_its_trailing_context_and_parses(tmp_path):
    repo, base, tip = _repo(tmp_path)
    ok, diff = review_diff(repo, base, tip)
    assert ok
    assert diff.endswith(" \n"), "the last hunk ends in a blank context line"
    assert patch_parses(diff) is None


def test_a_stripped_diff_is_what_read_as_cut_off(tmp_path):
    repo, base, tip = _repo(tmp_path)
    _, stripped = git_in("-C", str(repo), "diff", "--no-color", "--no-renames", f"{base}...{tip}")
    assert patch_parses(stripped + "\n") is not None


def test_git_raw_reports_a_failure_with_its_stderr(tmp_path):
    ok, out = git_raw("-C", str(tmp_path), "diff", "nosuchref...alsonone")
    assert not ok and out
