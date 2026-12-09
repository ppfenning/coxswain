"""Support for the epic tests that move a parent under a run: commits on main, a bare origin, and the work files that follow."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from tests.test_epic_driver import Runner, git, initiative


def commit_on_main(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", f"another initiative lands {name}", cwd=repo)


def first_then(t2_state: str = "ready") -> tuple[dict, dict]:
    """The work of the first run (t1-probe alone) and of the next (t1-probe approved and merged, t2-bench `t2_state`)."""
    one = initiative(two_phases=False)
    t1, t2 = one["items"]
    return {**one, "items": [t1]}, {**one, "items": [{**t1, "state": "approved", "merged": True}, {**t2, "state": t2_state}]}


def builds(runner: Runner) -> list[dict]:
    return [c for c in runner.calls if c["role"] == "build"]


def with_origin(repo: Path, tmp_path: Path) -> Path:
    """A bare origin that already holds main, as a deployment's clone has."""
    bare = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return bare


def lands_on_origin(bare: Path, scratch: Path, name: str, text: str) -> Callable[[], None]:
    """What another initiative does: land a commit on origin's main, from a clone of its own."""

    def land() -> None:
        other = scratch / "other-clone"
        git("clone", "-q", str(bare), str(other), cwd=scratch)
        (other / name).write_text(text, encoding="utf-8")
        git("add", "-A", cwd=other)
        git("commit", "-qm", f"another initiative lands {name}", cwd=other)
        git("push", "-q", "origin", "main", cwd=other)

    return land
