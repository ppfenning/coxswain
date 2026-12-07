"""The committed `.agent-render`, run by the lane's own edge on a patch that changes a parser, leaves the README Commands
block the gate test accepts. The clone links the shared `.venv` as a lane worktree does, so a render that imported the
installed `agent_tools` and not the clone's would leave the new help text out and the gate test would fail."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.render_on_touch import render_for_patch

REPO_ROOT = Path(__file__).resolve().parents[1]
OLD_HELP = "usage stats and cost for one run"
NEW_HELP = "usage stats and cost for one run, worded by the patch"
GATE_TEST = "tests/devtools/test_commands_render.py::test_the_committed_readme_commands_block_is_what_render_produces"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args], cwd=cwd, check=True, capture_output=True)


def test_the_committed_render_rule_leaves_a_readme_the_gate_test_accepts(tmp_path: Path) -> None:
    if shutil.which("uv") is None or not (REPO_ROOT / ".venv").is_dir():
        pytest.skip("needs uv and the checkout's .venv, as a lane worktree has")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(REPO_ROOT), str(clone)], check=True, capture_output=True)
    (clone / ".venv").symlink_to(REPO_ROOT / ".venv")
    shutil.copyfile(REPO_ROOT / ".agent-render", clone / ".agent-render")
    _git(clone, "commit", "-qam", "base", "--allow-empty")
    _git(clone, "tag", "base")
    parser = clone / "src" / "tools" / "agent_tools" / "cli.py"
    parser.write_text(parser.read_text(encoding="utf-8").replace(OLD_HELP, NEW_HELP, 1), encoding="utf-8")
    _git(clone, "commit", "-qam", "change a help string in the parser")
    env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}

    rows = render_for_patch(clone, "base", env)

    assert [row["passed"] for row in rows] == [True], rows
    assert NEW_HELP in (clone / "src" / "tools" / "README.md").read_text(encoding="utf-8")
    gate = subprocess.run(["uv", "run", "--frozen", "python", "-m", "pytest", "-q", GATE_TEST], cwd=clone, env=env, capture_output=True, text=True)
    assert gate.returncode == 0, gate.stdout[-2000:]
