"""A phase view reaches the runners a delegating runner holds, so the one that cuts a scratch sees the phase worktree."""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness.epic_branches import PhaseRunner, held_runners

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": "/usr/bin:/bin:/usr/local/bin",
}


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


def _checkout_and_phase_tree(tmp_path: Path) -> tuple[Path, Path, str, str]:
    """A shared checkout on main and a phase worktree one commit ahead: (shared, phase, main head, phase head)."""
    shared = tmp_path / "shared"
    shared.mkdir()
    _git("init", "-q", "-b", "main", cwd=shared)
    (shared / "a.txt").write_text("a\n", encoding="utf-8")
    _git("add", "-A", cwd=shared)
    _git("commit", "-q", "-m", "main", cwd=shared)
    phase = tmp_path / "phase"
    _git("worktree", "add", "-q", "-b", "phase", str(phase), cwd=shared)
    (phase / "b.txt").write_text("b\n", encoding="utf-8")
    _git("add", "-A", cwd=phase)
    _git("commit", "-q", "-m", "phase", cwd=phase)
    return shared, phase, _git("rev-parse", "HEAD", cwd=shared), _git("rev-parse", "HEAD", cwd=phase)


class Cutter:
    """The runner that cuts a scratch: its run reports the repo_dir and scratch_base it would cut from."""

    def __init__(self, repo_dir: Path, scratch_base: str | None) -> None:
        self.repo_dir = repo_dir
        self.repo_digest: str | None = None
        self.check_commands: list[str] = []
        self.gate_check_commands: dict[str, list[str]] = {}
        self.scratch_base = scratch_base
        self.assigned: list[str] = []

    def __setattr__(self, name: str, value: object) -> None:
        if "assigned" in vars(self):
            self.assigned.append(name)
        object.__setattr__(self, name, value)

    def run(self, *, role: str, **kwargs: object) -> tuple[str, Path, str | None]:
        return role, self.repo_dir, self.scratch_base


class Routing:
    """Holds its runners the way a role-routing runner does: `_default`, `_routed` by role and `_all`, never `_inner`."""

    def __init__(self, default: Cutter, routed: dict[str, Cutter]) -> None:
        object.__setattr__(self, "_default", default)
        object.__setattr__(self, "_routed", dict(routed))
        object.__setattr__(self, "_all", [default, *{id(r): r for r in routed.values() if r is not default}.values()])

    def run(self, *, role: str, **kwargs: object) -> tuple[str, Path, str | None]:
        inner = self._routed.get(role, self._default)
        return inner.run(role=role, **kwargs)

    def __getattr__(self, name: str) -> object:
        if not name.startswith("_"):
            for inner in self._all:
                if hasattr(inner, name):
                    return getattr(inner, name)
        raise AttributeError(name)


class Wrapper:
    """Delegates through `_inner`, the path the view already knew."""

    def __init__(self, inner: Cutter) -> None:
        self._inner = inner

    def run(self, **kwargs: object) -> object:
        return self._inner.run(**kwargs)

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


class Store:
    """Carries a repo_dir but is no runner: a view leaves it shared."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir


def test_a_delegating_runner_cuts_its_scratch_at_the_phase_worktree(tmp_path: Path) -> None:
    """Failed before held runners were reached: `_default` ran with the shared checkout and main's commit."""
    shared_dir, phase_dir, main_head, phase_head = _checkout_and_phase_tree(tmp_path)
    default, reviewer = Cutter(shared_dir, main_head), Cutter(shared_dir, main_head)
    runner = Routing(default, {"review": reviewer})

    view = PhaseRunner(runner, phase_dir, "dig", ["pytest"])

    assert main_head != phase_head
    assert view.run(role="build") == ("build", phase_dir, phase_head)
    assert view.run(role="review") == ("review", phase_dir, phase_head)
    assert view.repo_dir == phase_dir
    assert view.scratch_base == phase_head
    assert (default.repo_dir, default.scratch_base, default.assigned) == (shared_dir, main_head, [])
    assert (reviewer.repo_dir, reviewer.scratch_base, reviewer.assigned) == (shared_dir, main_head, [])


def test_one_runner_held_twice_is_one_view(tmp_path: Path) -> None:
    shared_dir, phase_dir, main_head, _ = _checkout_and_phase_tree(tmp_path)
    default = Cutter(shared_dir, main_head)
    view = PhaseRunner(Routing(default, {"build": default}), phase_dir, None, [])

    assert view._routed["build"] is view._default
    assert view._all == [view._default]


def test_inner_delegation_still_gets_the_phase_worktree_and_its_commit(tmp_path: Path) -> None:
    shared_dir, phase_dir, main_head, phase_head = _checkout_and_phase_tree(tmp_path)
    inner = Cutter(shared_dir, main_head)
    view = PhaseRunner(Wrapper(inner), phase_dir, None, [])

    assert view.run(role="build") == ("build", phase_dir, phase_head)
    assert view.repo_dir == phase_dir
    assert (inner.repo_dir, inner.assigned) == (shared_dir, [])


def test_a_runner_lacking_the_values_gets_none_of_them(tmp_path: Path) -> None:
    view = PhaseRunner(object(), tmp_path, None, [])

    assert not hasattr(view, "repo_dir")
    assert not hasattr(view, "scratch_base")


def test_scratch_base_is_none_when_the_phase_tree_is_no_repository(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    view = PhaseRunner(Cutter(tmp_path, "abc"), plain, None, [])

    assert view.scratch_base is None
    assert view.run(role="build") == ("build", plain, None)


def test_held_objects_that_are_not_runners_stay_shared(tmp_path: Path) -> None:
    store = Store(tmp_path)
    runner = Routing(Cutter(tmp_path, None), {})
    object.__setattr__(runner, "_store", store)

    view = PhaseRunner(runner, tmp_path / "phase", None, [])

    assert view._store is store


def test_held_runners_names_the_private_attributes_that_hold_runners(tmp_path: Path) -> None:
    cutter, store = Cutter(tmp_path, None), Store(tmp_path)
    attrs = {
        "_default": cutter,
        "_routed": {"review": cutter},
        "_all": [cutter],
        "_pair": (store, cutter),
        "_store": store,
        "_inner": cutter,
        "public": cutter,
        "_none": None,
        "_empty": [],
    }

    assert held_runners(attrs) == {
        "_default": cutter,
        "_routed": {"review": cutter},
        "_all": [cutter],
        "_pair": (store, cutter),
    }
