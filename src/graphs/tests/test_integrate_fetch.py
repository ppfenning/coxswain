"""2026-12-02: the lander pushes the integrate branch holding the conflicted merge, and another clone's epic run fetches
it and builds from it. The hop between them, over a real bare origin and two real clones; no stand-in for any seam.

The clone that builds already holds a local `epic/demo/integrate`, the state the three failed attempts left behind.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness import epic_branches, landing_git
from harness.phase_remote import Kind
from tests.test_integrate_scan import _ctx, _git

BRANCH = "epic/demo/integrate"


def _commit(repo: Path, text: str, message: str) -> None:
    (repo / "ship.txt").write_text(text, encoding="utf-8")
    _git(repo, "add", "ship.txt")
    _git(repo, "commit", "-q", "-m", message)


def test_a_clone_with_a_stale_integrate_branch_builds_from_the_pushed_conflicted_merge(tmp_path: Path) -> None:
    origin, lander, builder = tmp_path / "origin.git", tmp_path / "lander", tmp_path / "builder"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(lander)], check=True, capture_output=True)
    _commit(lander, "base\n", "base")
    _git(lander, "push", "-q", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(origin), str(builder)], check=True, capture_output=True)
    _git(builder, "branch", BRANCH, "main")  # what an earlier attempt left: a local branch cut before the merge

    _git(lander, "checkout", "-q", "-b", "init/demo")
    _commit(lander, "initiative wrote this\n", "initiative")
    _git(lander, "checkout", "-q", "main")
    _commit(lander, "main wrote this\n", "main")
    _git(lander, "checkout", "-q", "init/demo")
    _git(lander, "checkout", "-q", "-b", BRANCH)
    _git(lander, "merge", "--no-edit", "main", check=False)  # conflicts: ship.txt keeps both sides and its markers
    _git(lander, "commit", "-q", "-a", "-m", "integrate: main merged in, conflict markers present")
    _git(lander, "push", "-q", "origin", BRANCH)

    outcome = epic_branches.fetch_phase_branches(_ctx(tmp_path, None, builder), [BRANCH])[BRANCH]

    assert outcome.kind != Kind.FETCH_FAILED, outcome
    text = _git(builder, "show", f"{BRANCH}:ship.txt")
    assert "initiative wrote this" in text and "main wrote this" in text, text
    tree = tmp_path / "tree"
    _git(builder, "worktree", "add", "-q", "--detach", str(tree), BRANCH)
    assert landing_git.marked_hunks(tree, ["ship.txt"]) == {"ship.txt": [(1, 5)]}, "the builder's tree holds the conflict"
