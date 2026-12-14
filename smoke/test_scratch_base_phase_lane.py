"""2026-12-14: a revision built on main's tip, not the phase base, because a routed runner kept the team checkout.

A profile that routes the review roles (`host_providers`) makes the run's runner a `RoleRunner` over several
`ClaudeCodeRunner`s, each built with the team checkout, whose HEAD is main. The phase lane opens the builder's tree at
the phase base and hands the runner through `builder_runner`. The installed harness runs here: a real team repository
on main, a real phase branch holding a file main lacks, a real worktree of it at the base, and the real
`RoleRunner`, `PhaseRunner` and `ClaudeCodeRunner`. The scratch each routed runner cuts must hold that file and sit
at the full base sha, though the base is given abbreviated. Nothing is patched.
"""

from __future__ import annotations

PROBE = """import json, subprocess, sys
from pathlib import Path

from harness.phase_lane import builder_runner
from harness.role_runner import RoleRunner
from runner.claude_code_runner import ClaudeCodeRunner

root = Path({root!r})
team, tree = root / "team", root / "tree"


def git(path, *args):
    done = subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True, text=True)
    return done.stdout.strip()


team.mkdir(parents=True)
git(team, "init", "-q", "-b", "main")
(team / "a.txt").write_text("a\\n", encoding="utf-8")
git(team, "add", ".")
git(team, "commit", "-q", "-m", "a")
git(team, "checkout", "-q", "-b", "phase")
(team / "phase_only.txt").write_text("phase\\n", encoding="utf-8")
git(team, "add", ".")
git(team, "commit", "-q", "-m", "phase")
base = git(team, "rev-parse", "HEAD")
git(team, "checkout", "-q", "main")
git(team, "worktree", "add", "--detach", str(tree), base)

profile = {{"tiers": {{"cheap": "m-cheap", "standard": "m-std", "deep": "m-deep"}}}}
default, routed = ClaudeCodeRunner(profile, repo_dir=team), ClaudeCodeRunner(profile, repo_dir=team)
shared = RoleRunner(default, {{"review_charter": routed}})
view = builder_runner(shared, tree, base[:10])

seen = {{}}
for name, role in (("build", None), ("review_charter", "review_charter")):
    inner = view._routed[role] if role else view._default
    parent, scratch = inner._make_scratch("build")
    try:
        seen[name] = {{"phase_only": (scratch / "phase_only.txt").is_file(), "head": git(scratch, "rev-parse", "HEAD")}}
    finally:
        inner._drop_scratch(parent, scratch)
print(json.dumps({{"base": base, "scratch_base": view.scratch_base, "team_head": git(team, "rev-parse", "HEAD"),
                  "shared_base": default.scratch_base, "seen": seen}}))
"""


def test_a_scratch_of_a_role_routed_runner_is_cut_at_the_phase_base_not_the_team_checkout(sandbox, tmp_path):
    report = sandbox.python_json(PROBE.format(root=str(tmp_path / "scratch-base")))
    base = report["base"]
    assert report["team_head"] != base, "the team checkout must sit on main, away from the base"
    assert report["scratch_base"] == base, report  # the lane resolved the abbreviated base to its full sha
    assert report["shared_base"] is None, report  # the shared runner is never assigned
    assert report["seen"] == {
        "build": {"phase_only": True, "head": base},
        "review_charter": {"phase_only": True, "head": base},
    }, report
