"""The build scratch is cut at a stated base, and a scratch that lands on any other commit is refused."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import phase_lane
from harness.lane_feedback import refusal_feedback
from harness.role_runner import RoleRunner
from runner.anthropic_runner import AnthropicRunner
from runner.claude_code_runner import ClaudeCodeRunner
from runner.claude_scratch import ScratchBaseMismatch, scratch_base_fault
from runner.openai_compatible_runner import OpenAICompatibleRunner
from runner.protocol import RunnerError

PROFILE = {"tiers": {"cheap": "m-cheap", "standard": "m-std", "deep": "m-deep"}}
BASE = "a" * 40
OTHER = "b" * 40


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real repository: main holds a.txt, a side branch adds side.txt, and HEAD is back on main."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "a")
    _git(path, "checkout", "-q", "-b", "side")
    (path / "side.txt").write_text("side\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "side")
    _git(path, "checkout", "-q", "main")
    return path


def test_no_base_or_an_equal_base_is_no_fault() -> None:
    assert scratch_base_fault(None, BASE) is None
    assert scratch_base_fault(BASE, BASE) is None


def test_a_different_base_names_both_commits_in_full() -> None:
    fault = scratch_base_fault(BASE, OTHER)
    assert fault is not None
    assert fault.startswith("scratch_base_mismatch")
    assert BASE in fault
    assert OTHER in fault
    assert "\n" not in fault


def test_a_scratch_cut_at_a_side_branch_commit_holds_its_files_while_head_is_on_main(repo: Path) -> None:
    side = _git(repo, "rev-parse", "side")
    runner = ClaudeCodeRunner(PROFILE, repo_dir=repo)
    assert runner.scratch_base is None
    runner.scratch_base = side
    parent, scratch = runner._make_scratch("build")
    try:
        assert (scratch / "side.txt").is_file()
        assert _git(scratch, "rev-parse", "HEAD") == side
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    finally:
        runner._drop_scratch(parent, scratch)
    assert not parent.exists()


def test_a_scratch_with_no_base_is_cut_at_head(repo: Path) -> None:
    runner = ClaudeCodeRunner(PROFILE, repo_dir=repo)
    parent, scratch = runner._make_scratch("build")
    try:
        assert not (scratch / "side.txt").exists()
        assert _git(scratch, "rev-parse", "HEAD") == _git(repo, "rev-parse", "HEAD")
    finally:
        runner._drop_scratch(parent, scratch)


def test_a_scratch_whose_head_differs_from_the_stated_base_is_refused_and_removed(repo: Path) -> None:
    """An abbreviated sha resolves for the add, but HEAD reads back in full, so the two strings differ."""
    side = _git(repo, "rev-parse", "side")
    short = side[:10]
    runner = ClaudeCodeRunner(PROFILE, repo_dir=repo)
    runner.scratch_base = short
    with pytest.raises(ScratchBaseMismatch) as err:
        runner._make_scratch("build")
    assert isinstance(err.value, RunnerError)
    text = str(err.value)
    assert text.startswith("scratch_base_mismatch")
    assert short in text
    assert side in text
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_a_mismatch_written_as_a_failed_build_row_is_never_fed_back_to_the_builder() -> None:
    """The lane writes a raised RunnerError as the task's failed `build` row; the next build's feedback reads only
    verdicts on a change (handoff, checks), so a harness fault in that row is not handed to the builder as its own."""
    error = scratch_base_fault(BASE, OTHER)
    row = {
        "run_id": "r1",
        "step": "t/build",
        "kind": "build",
        "ok": False,
        "result_json": {"error": error},
        "finished_at": "2026-12-14T00:00:00",
    }
    assert refusal_feedback([row]) == ""


class _Client:
    """Stands in for the anthropic SDK client the real AnthropicRunner calls: the network is the only seam replaced."""

    def __init__(self) -> None:
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs: object) -> object:
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text='{"ok": true}')])


def _tree_at_side(repo: Path, tmp_path: Path) -> tuple[Path, str]:
    """A worktree detached at the side branch's commit, as the lane cuts a builder's tree, and that commit."""
    side = _git(repo, "rev-parse", "side")
    tree = tmp_path / "tree"
    _git(repo, "worktree", "add", "-q", "--detach", str(tree), side)
    return tree, side


def test_a_role_runner_view_cuts_every_routed_and_default_scratch_at_the_phase_tree_not_the_team_checkout(
    repo: Path, tmp_path: Path
) -> None:
    """E1, 2026-12-14: with `host_providers` the run's runner is a RoleRunner, whose routed `run` read the shared
    runner's `repo_dir` (the team checkout, on main) instead of the phase tree's, so the build never saw the phase's files."""
    default, routed = ClaudeCodeRunner(PROFILE, repo_dir=repo), ClaudeCodeRunner(PROFILE, repo_dir=repo)
    shared = RoleRunner(default, {"build": routed})
    tree, side = _tree_at_side(repo, tmp_path)
    view = phase_lane.builder_runner(shared, tree)
    opened = [(runner, runner._thread("t1", "build")) for runner in (view._default, view._routed["build"])]
    try:
        for _, state in opened:
            assert _git(state["scratch"], "rev-parse", "HEAD") == side
            assert (state["scratch"] / "side.txt").is_file()
        assert (default.repo_dir, default.scratch_base, routed.repo_dir) == (repo, None, repo)
    finally:
        for runner, state in opened:
            runner._drop_scratch(state["parent"], state["scratch"])


def test_an_openai_compatible_runner_forwards_the_views_repo_dir_and_scratch_base_to_its_real_delegate(
    repo: Path, tmp_path: Path
) -> None:
    profile = {
        "endpoint_env": "SCRATCH_BASE_TEST_URL",
        "capabilities": {"structured_output": False},
        "tiers": {"cheap": "local/m-small", "standard": "anthropic/claude-m", "deep": "remote/m-big"},
    }
    runner = OpenAICompatibleRunner(
        profile,
        role_skills={},
        env={"SCRATCH_BASE_TEST_URL": "http://127.0.0.1:9"},
        delegate_factory=lambda p, **kw: AnthropicRunner(p, client=_Client(), **kw),
    )
    runner.repo_dir = repo
    tree, side = _tree_at_side(repo, tmp_path)
    view = phase_lane.builder_runner(runner, tree)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    view.run(role="build", tier="standard", schema=schema, prompt="go")
    assert isinstance(runner._delegate, AnthropicRunner)
    assert (runner._delegate.repo_dir, runner._delegate.scratch_base) == (tree, side)
    assert (runner.repo_dir, runner.scratch_base) == (repo, None)  # the shared runner is never assigned
