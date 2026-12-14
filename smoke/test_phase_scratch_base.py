"""A phase lane on a host whose profile routes review roles builds from the phase worktree, not the shared checkout.

The shared checkout is on main. The phase worktree is one commit ahead and holds a file main lacks. The run's runner is
a real `RoleRunner` over real Claude Code runners (a default one for the build, a routed one for a review role, as
`host_providers` makes it), seen through the phase's `PhaseRunner` view. The real `git worktree add` cuts the scratch
for the build and for the routed role; both must hold the phase-only file.

Limit: no model runs. The scratch is cut through the runner's own `_make_scratch`, the call a build and a thread make.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness.epic_branches import PhaseRunner
from harness.role_runner import RoleRunner
from runner.claude_code_runner import ClaudeCodeRunner
from runner.claude_scratch import drop_scratch

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": "/usr/bin:/bin:/usr/local/bin",
}
PHASE_ONLY = "proxy_forward_notes.txt"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, name: str) -> None:
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)


def test_a_routed_profiles_build_scratch_holds_the_phase_files_main_lacks(tmp_path: Path) -> None:
    shared, phase = tmp_path / "shared", tmp_path / "phase"
    shared.mkdir()
    _git(shared, "init", "-q", "-b", "main")
    _commit(shared, "a.txt")
    _git(shared, "worktree", "add", "-q", "-b", "epic-phase", str(phase))
    _commit(phase, PHASE_ONLY)
    main_head, phase_head = _git(shared, "rev-parse", "HEAD"), _git(phase, "rev-parse", "HEAD")

    profile = {"tiers": {"build": "model-a"}}
    default, reviewer = ClaudeCodeRunner(profile, repo_dir=shared), ClaudeCodeRunner(profile, repo_dir=shared)
    view = PhaseRunner(RoleRunner(default, {"review_charter": reviewer}), phase, None, [])

    assert main_head != phase_head
    for held in (view._default, view._routed["review_charter"]):
        parent, scratch = held._make_scratch("build")
        try:
            assert _git(scratch, "rev-parse", "HEAD") == phase_head
            assert (scratch / PHASE_ONLY).exists()
        finally:
            drop_scratch(held.repo_dir, parent, scratch)
    assert default.repo_dir == reviewer.repo_dir == shared.resolve()
