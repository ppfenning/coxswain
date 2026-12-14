"""A phase view carries the scratch base it is given and reaches the runners a delegating runner holds.

The end-to-end path, a real `RoleRunner` over real Claude Code runners cutting a scratch at the phase worktree, is
`smoke/test_phase_scratch_base.py`.
"""

from __future__ import annotations

from pathlib import Path

from harness.epic_branches import PhaseRunner, held_runners


class Leaf:
    """A runner as `held_runners` sees one: it has a `repo_dir` and a `run`."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self.scratch_base: str | None = None

    def run(self, **kwargs: object) -> None:
        return None


class Store:
    """Carries a repo_dir but is no runner: a view leaves it shared."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir


def test_a_view_carries_the_scratch_base_it_is_given(tmp_path: Path) -> None:
    view = PhaseRunner(Leaf(tmp_path), tmp_path / "phase", None, [], scratch_base="abc")

    assert view.scratch_base == "abc"
    assert view.repo_dir == tmp_path / "phase"


def test_a_runner_lacking_the_values_gets_none_of_them(tmp_path: Path) -> None:
    view = PhaseRunner(object(), tmp_path, None, [], scratch_base="abc")

    assert not hasattr(view, "repo_dir")
    assert not hasattr(view, "scratch_base")


def test_held_runners_names_the_private_attributes_that_hold_runners(tmp_path: Path) -> None:
    leaf, store = Leaf(tmp_path), Store(tmp_path)
    attrs = {
        "_default": leaf,
        "_routed": {"review": leaf},
        "_all": [leaf],
        "_pair": (store, leaf),
        "_store": store,
        "_inner": leaf,
        "public": leaf,
        "_none": None,
        "_empty": [],
    }

    assert held_runners(attrs) == {
        "_default": leaf,
        "_routed": {"review": leaf},
        "_all": [leaf],
        "_pair": (store, leaf),
    }
