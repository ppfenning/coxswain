"""Two phases share one runner without sharing its repo_dir, repo_digest or check_commands."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness import epic as epic_module
from harness.epic import Ctx, PhaseRunner, run_phase_tasks
from harness.role_runner import RoleRunner
from harness.runners import _DelegatingFastPath
from tests.test_epic_driver import (  # noqa: F401
    TASK_IDS,
    Runner,
    cart,
    drive,
    initiative,
    new_file_patch,
    repo,
)
from tests.test_epic_only_subset import _ctx

PHASE_OF = {"t1-probe": "p1-foundations", "t2-bench": "p1-foundations", "t3-cutover": "p2-rollout"}
WATCHED = ("repo_dir", "repo_digest", "check_commands")


class Recording(Runner):
    """Records the repo_dir every node call sees, and every assignment to the watched names after construction."""

    repo_dir: Path | None = None
    repo_digest: str | None = None
    check_commands: list[str] = []  # noqa: RUF012

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.assigned: list[str] = []
        self.seen: list[tuple[str, Path | None]] = []
        self.closes = 0

    def __setattr__(self, name: str, value) -> None:
        if name in WATCHED and hasattr(self, "assigned"):
            self.assigned.append(name)
        object.__setattr__(self, name, value)

    def run(self, **kwargs):
        time.sleep(0.01)  # keeps the two phases inside the runner together
        task = next((t for t in TASK_IDS if t in kwargs["prompt"]), None)
        with self.lock:
            self.seen.append((task, self.repo_dir))
        return super().run(**kwargs)

    def close(self) -> None:
        self.closes += 1


def _two_independent_phases() -> dict:
    work = initiative()
    next(i for i in work["items"] if i["id"] == "t3-cutover")["needs"] = []
    return work


def _run_both_phases(ctx: Ctx, work: dict) -> None:
    errors: list[BaseException] = []

    def phase(name: str) -> None:
        try:
            run_phase_tasks(ctx, initiative=work, phase=name, parents=(), items=work["items"])
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=phase, args=(n,)) for n in ("p1-foundations", "p2-rollout")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def _assert_each_call_saw_its_own_worktree(ctx: Ctx, leaf: Recording) -> None:
    tasked = [(t, d) for t, d in leaf.seen if t]
    assert {t for t, _ in tasked} == set(TASK_IDS)
    assert all(d == ctx.phase_worktree(PHASE_OF[t]) for t, d in tasked)
    assert leaf.assigned == []
    assert leaf.closes == 0


def test_two_phases_in_two_threads_each_see_only_their_own_worktree(repo, cart, tmp_path) -> None:  # noqa: F811
    leaf = Recording({t: new_file_patch(f"{t}.txt") for t in TASK_IDS})
    ctx, work = _ctx(repo, cart, tmp_path, leaf), _two_independent_phases()
    epic_module.mirror_read(ctx, work["items"])
    _run_both_phases(ctx, work)
    _assert_each_call_saw_its_own_worktree(ctx, leaf)


def test_the_delegating_fast_path_hands_each_inner_run_its_own_worktree(repo, cart, tmp_path) -> None:  # noqa: F811
    leaf = Recording({t: new_file_patch(f"{t}.txt") for t in TASK_IDS})
    wrapper = _DelegatingFastPath(leaf, object(), {}, {})
    ctx, work = _ctx(repo, cart, tmp_path, wrapper), _two_independent_phases()
    epic_module.mirror_read(ctx, work["items"])
    _run_both_phases(ctx, work)
    _assert_each_call_saw_its_own_worktree(ctx, leaf)


def test_run_epic_closes_the_runner_once_after_every_phase(repo, cart, tmp_path) -> None:  # noqa: F811
    leaf = Recording({t: new_file_patch(f"{t}.txt") for t in TASK_IDS})
    result, _ = drive(repo, cart, tmp_path, runner=leaf)
    assert len(result["phases"]) == 2
    assert leaf.closes == 1
    assert leaf.assigned == []


def test_a_phase_view_overrides_the_three_names_and_leaves_the_shared_runner_alone() -> None:
    leaf = Recording({})
    view = PhaseRunner(leaf, Path("/wt/a"), "digest", ["pytest"])
    assert (view.repo_dir, view.repo_digest, view.check_commands) == (Path("/wt/a"), "digest", ["pytest"])
    assert leaf.repo_dir is None
    assert leaf.assigned == []
    assert not hasattr(PhaseRunner(object(), Path("/wt/a"), None, []), "repo_dir")


class _Inner:
    """A routed runner built with the team checkout: it reports the repo_dir and scratch_base a call finds on it."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir: Path | None = repo_dir
        self.scratch_base: str | None = None

    def run(self, *, role: str, **kwargs) -> tuple[Path | None, str | None]:
        return self.repo_dir, self.scratch_base


def test_a_view_of_a_role_runner_points_every_routed_runner_at_the_phase_tree_and_base(tmp_path: Path) -> None:
    team, tree = tmp_path / "team", tmp_path / "tree"
    default, routed = _Inner(team), _Inner(team)
    shared = RoleRunner(default, {"review_charter": routed})
    view = PhaseRunner(shared, tree, None, [], None, "c" * 40)
    assert view.run(role="build") == (tree, "c" * 40)
    assert view.run(role="review_charter") == (tree, "c" * 40)
    assert shared.run(role="build") == (team, None)
    assert shared.run(role="review_charter") == (team, None)
    assert (default.repo_dir, routed.repo_dir, default.scratch_base) == (team, team, None)


def test_a_phase_view_holds_scratch_base_only_for_a_runner_that_has_one() -> None:
    assert PhaseRunner(_Inner(Path("/wt/a")), Path("/wt/b"), None, [], None, "d" * 40).scratch_base == "d" * 40
    assert not hasattr(PhaseRunner(object(), Path("/wt/b"), None, [], None, "d" * 40), "scratch_base")


def test_a_phase_view_refuses_a_new_class_rather_than_retype_the_shared_runner() -> None:
    leaf = Recording({})
    view = PhaseRunner(leaf, Path("/wt/a"), "digest", ["pytest"])
    with pytest.raises(TypeError, match="read-only"):
        object.__setattr__(view, "__class__", dict)
    assert type(leaf) is Recording and view.__class__ is Recording


def test_items_lock_stays_out_of_comparison_and_repr() -> None:
    field = Ctx.__dataclass_fields__["items_lock"]
    assert (field.compare, field.repr) == (False, False)


def test_phase_runner_invokes_fast_path_run_and_consult_while_isolating_inner_worktree() -> None:
    from runner.protocol import NodeResult
    from runner.system_one import Answer, Choice, Question, RoleSetting, RoleSpec

    class _Decider:
        def __init__(self) -> None:
            self.calls = 0

        def decide(self, question: Question, state: object) -> Answer:
            self.calls += 1
            return Answer(kind="choice", value="approve", probabilities={"approve": 0.95, "revise": 0.05}, confidence=0.95)

    class _Leaf:
        repo_dir: Path | None = None
        repo_digest: str | None = None
        check_commands: list[str] = []  # noqa: RUF012

        def __init__(self) -> None:
            self.seen_dirs: list[Path | None] = []

        def run(self, **kwargs) -> NodeResult:
            self.seen_dirs.append(self.repo_dir)
            return NodeResult({"verdict": "approve", "findings": [], "rationale": "ok"})

    spec = RoleSpec(
        build=lambda req: (Choice("ok?", ("approve", "revise")), {}),
        render=lambda ans: {"verdict": ans.value, "fast": True},
        agrees=lambda ans, res: res.get("verdict") == ans.value,
    )
    leaf = _Leaf()
    decider = _Decider()
    fast = _DelegatingFastPath(
        leaf, decider, {"review_charter": RoleSetting("on", 0.8), "plan": RoleSetting("shadow", 0.8)},
        {"review_charter": spec, "plan": spec},
    )
    view = PhaseRunner(fast, Path("/wt/phase-a"), "dig-a", ["pytest -q"])

    # Delegated attributes still read from the phase view, not the shared leaf.
    assert (view.repo_dir, view.repo_digest, view.check_commands) == (Path("/wt/phase-a"), "dig-a", ["pytest -q"])
    assert leaf.repo_dir is None

    # consult() reaches FastPathRunner instead of failing on the inner leaf.
    consulted = view.consult("review_charter", {"prompt": "check"})
    assert consulted is not None and consulted[0].value == "approve"
    assert decider.calls == 1

    # run() executes FastPathRunner.run (consuming the consulted answer and short-circuiting in mode='on').
    fast_out = view.run(role="review_charter", schema={}, prompt="check")
    assert fast_out == {"verdict": "approve", "fast": True}
    assert decider.calls == 1
    assert leaf.seen_dirs == []

    # When FastPathRunner delegates to self._inner.run, the inner leaf sees the phase view's repo_dir.
    shadow_out = view.run(role="plan", schema={}, prompt="plan it")
    assert shadow_out["verdict"] == "approve"
    assert decider.calls == 2
    assert leaf.seen_dirs == [Path("/wt/phase-a")]
    assert leaf.repo_dir is None
