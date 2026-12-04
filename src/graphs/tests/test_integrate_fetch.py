"""2026-12-02: the lander pushes the integrate branch holding the conflicted merge, and another clone's epic run fetches
it and builds from it. The hop between them, over a real bare origin and two real clones; no stand-in for any seam.

The clone that builds already holds a local `epic/demo/integrate`, the state the three failed attempts left behind.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness import epic, epic_branches, landing_git
from harness.phase_remote import Kind

BRANCH = "epic/demo/integrate"


def _git(repo: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=repo, check=check,
                          capture_output=True, text=True)
    return done.stdout


def _commit(repo: Path, text: str, message: str) -> None:
    (repo / "ship.txt").write_text(text, encoding="utf-8")
    _git(repo, "add", "ship.txt")
    _git(repo, "commit", "-q", "-m", message)


def _ctx(tmp_path: Path, repo: Path) -> epic.Ctx:
    return epic.Ctx(
        repo=repo, cartridge={}, runner=None, specs={}, run_id="r1", date="2026-12-04", max_parallel=1,
        ledger_path=tmp_path / "ledger", provider_profile="p", runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt",
        assume=None, fix_attempts=None, initiative_id="demo", default_ref="main",
    )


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

    outcome = epic_branches.fetch_phase_branches(_ctx(tmp_path, builder), [BRANCH])[BRANCH]

    assert outcome.kind != Kind.FETCH_FAILED, outcome
    text = _git(builder, "show", f"{BRANCH}:ship.txt")
    assert "initiative wrote this" in text and "main wrote this" in text, text
    tree = tmp_path / "tree"
    _git(builder, "worktree", "add", "-q", "--detach", str(tree), BRANCH)
    assert landing_git.marked_hunks(tree, ["ship.txt"]) == {"ship.txt": [(1, 5)]}, "the builder's tree holds the conflict"

    _commit(tree, "initiative wrote this\nmain wrote this\n", "resolve")
    assert landing_git.marked_hunks(tree, ["ship.txt"]) == {}
    assert (tree / "ship.txt").read_text(encoding="utf-8") == "initiative wrote this\nmain wrote this\n"
