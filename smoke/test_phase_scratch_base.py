"""A phase lane on a host whose profile routes review roles builds from the phase worktree, not the shared checkout.

The shared checkout is on main. The phase worktree is one commit ahead and holds a file main lacks. The run's runner is
a real `RoleRunner` over real Claude Code runners (a default one for the build, a routed one for a review role, as
`host_providers` makes it), seen through the phase's `PhaseRunner` view. The real `git worktree add` cuts the scratch
for the build and for the routed role; both must hold the phase-only file.

Limit: no model runs. The scratch is cut through the runner's own `_make_scratch`, the call a build and a thread make.
"""

from __future__ import annotations

from harness.epic_branches import PhaseRunner, head_commit
from harness.role_runner import RoleRunner
from runner.claude_code_runner import ClaudeCodeRunner
from runner.claude_scratch import drop_scratch

PHASE_ONLY = "proxy_forward_notes.txt"


def test_a_routed_profiles_build_scratch_holds_the_phase_files_main_lacks(sandbox) -> None:
    git = sandbox.git
    shared, phase = sandbox.home / "shared", sandbox.home / "phase"
    shared.mkdir()
    git(shared, "init", "-q", "-b", "main")
    (shared / "a.txt").write_text("a\n", encoding="utf-8")
    git(shared, "add", "-A")
    git(shared, "commit", "-q", "-m", "main")
    git(shared, "worktree", "add", "-q", "-b", "epic-phase", str(phase))
    (phase / PHASE_ONLY).write_text("notes\n", encoding="utf-8")
    git(phase, "add", "-A")
    git(phase, "commit", "-q", "-m", "phase")
    main_head, phase_head = git(shared, "rev-parse", "HEAD"), git(phase, "rev-parse", "HEAD")

    profile = {"tiers": {"build": "model-a"}}
    default, reviewer = ClaudeCodeRunner(profile, repo_dir=shared), ClaudeCodeRunner(profile, repo_dir=shared)
    view = PhaseRunner(
        RoleRunner(default, {"review_charter": reviewer}), phase, None, [], scratch_base=head_commit(phase)
    )

    assert main_head != phase_head
    for held in (view._default, view._routed["review_charter"]):
        parent, scratch = held._make_scratch("build")
        try:
            assert git(scratch, "rev-parse", "HEAD") == phase_head
            assert (scratch / PHASE_ONLY).exists()
        finally:
            drop_scratch(held.repo_dir, parent, scratch)
    assert default.repo_dir == reviewer.repo_dir == shared.resolve()
