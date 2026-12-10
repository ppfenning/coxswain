"""`.agent-render` rules: the parse and the trigger take literals, the edge runs a rule's command in a temp git repo."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.render_on_touch import parse_render_rules, render_for_patch, triggered

RULES = [("docs/*.md", "render docs"), ("src/*.py", "render api"), ("docs/*.md", "render docs"), ("*.toml", "render docs")]


def test_a_rule_line_splits_into_glob_and_command_and_keeps_the_command_text():
    text = "docs/*.md => python -m tool render --write README.md\n"
    assert parse_render_rules(text) == [("docs/*.md", "python -m tool render --write README.md")]


def test_comments_blank_lines_and_lines_without_the_separator_are_dropped():
    text = "# a comment\n\n   \nno separator here\ndocs/* =>cmd\na/* => one\n  # indented comment\nb/* => two\n"
    assert parse_render_rules(text) == [("a/*", "one"), ("b/*", "two")]


def test_a_rule_with_an_empty_glob_or_command_is_dropped():
    assert parse_render_rules(" => cmd\nsrc/* => \n") == []


def test_a_matching_path_returns_its_command():
    assert triggered([("docs/*.md", "render")], ["docs/a.md", "x.py"]) == ["render"]


def test_no_matching_path_returns_nothing():
    assert triggered([("docs/*.md", "render")], ["src/a.py"]) == []


def test_commands_come_back_in_file_order_and_once_each():
    assert triggered(RULES, ["pyproject.toml", "src/a.py", "docs/b.md"]) == ["render docs", "render api"]


def test_the_glob_is_matched_against_the_full_path_and_case_sensitively():
    assert triggered([("README.md", "r")], ["docs/README.md", "readme.md"]) == []
    assert triggered([("docs/*", "r")], ["docs/deep/a.md"]) == ["r"]


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    )


def repo_with_change(tmp_path: Path, rules: str | None, changed: str) -> Path:
    """A repo with a base commit and a second commit that adds `changed`; returns the repo path."""
    git(tmp_path, "init", "-q")
    (tmp_path / "base.txt").write_text("base\n", encoding="utf-8")
    if rules is not None:
        (tmp_path / ".agent-render").write_text(rules, encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "tag", "base")
    target = tmp_path / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("changed\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "patch")
    return tmp_path


def test_a_triggered_rule_runs_its_command_in_the_worktree(tmp_path: Path):
    repo = repo_with_change(tmp_path, "docs/*.md => echo rendered > rendered.txt\n", "docs/a.md")
    rows = render_for_patch(repo, "base", {"PATH": "/usr/bin:/bin"})
    assert [row["name"] for row in rows] == ["echo rendered > rendered.txt"]
    assert (repo / "rendered.txt").read_text(encoding="utf-8") == "rendered\n"


def test_a_patch_matching_no_rule_runs_nothing(tmp_path: Path):
    repo = repo_with_change(tmp_path, "docs/*.md => echo rendered > rendered.txt\n", "src/a.py")
    assert render_for_patch(repo, "base", {"PATH": "/usr/bin:/bin"}) == []
    assert not (repo / "rendered.txt").exists()


def test_a_worktree_with_no_rules_file_runs_nothing(tmp_path: Path):
    repo = repo_with_change(tmp_path, None, "docs/a.md")
    assert render_for_patch(repo, "base", {"PATH": "/usr/bin:/bin"}) == []


def test_a_failing_command_comes_back_as_a_row_and_does_not_raise(tmp_path: Path):
    repo = repo_with_change(tmp_path, "docs/*.md => exit 3\n", "docs/a.md")
    rows = render_for_patch(repo, "base", {"PATH": "/usr/bin:/bin"})
    assert len(rows) == 1
    assert rows[0]["passed"] is False


REPO_ROOT = Path(__file__).resolve().parents[3]
OLD_HELP = "usage stats and cost for one run"
NEW_HELP = "usage stats and cost for one run, as the clone's parser words it"
RENDER_COMMAND = (
    'PYTHONPATH="$PWD/src/tools:$PWD/src/graphs:$PWD/src/cartridges:$PWD" uv run --frozen python -m devtools commands render'
)
GATE_TEST = "tests/devtools/test_commands_render.py::test_the_committed_readme_commands_block_is_what_render_produces"


def test_the_real_render_command_rewrites_a_stale_readme_block_in_a_linked_clone(tmp_path: Path):
    """The committed rule's real command, under a linked `.venv` like a lane worktree, restores a stale Commands block."""
    if shutil.which("uv") is None or not (REPO_ROOT / ".venv").is_dir():
        pytest.skip("needs uv and the checkout's .venv, as a lane worktree has")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(REPO_ROOT), str(clone)], check=True, capture_output=True)
    (clone / ".venv").symlink_to(REPO_ROOT / ".venv")
    shutil.copyfile(REPO_ROOT / ".agent-render", clone / ".agent-render")  # the rules under test, committed or not
    readme = clone / "src" / "tools" / "README.md"
    committed = readme.read_text(encoding="utf-8")
    begin = committed.index("commands:begin")
    readme.write_text(committed[:begin] + committed[begin:].replace("\ncox ", "\ncox STALE ", 1), encoding="utf-8")
    assert readme.read_text(encoding="utf-8") != committed
    git(clone, "commit", "-qam", "stale readme")
    git(clone, "tag", "base")
    parser = clone / "src" / "tools" / "agent_tools" / "cli.py"
    parser.write_text(parser.read_text(encoding="utf-8").replace(OLD_HELP, NEW_HELP, 1), encoding="utf-8")
    git(clone, "commit", "-qam", "change a help string in the parser")
    # UV_NO_SYNC as a lane sets it (`shared_venv_env`): the clone's .venv links the checkout's, and a syncing `uv run`
    # would rewrite that shared editable install into this temp clone, breaking every later import of agent_tools.
    env = {**{key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}, "UV_NO_SYNC": "1"}

    rows = render_for_patch(clone, "base", env)

    assert [row["name"] for row in rows] == [RENDER_COMMAND]
    assert rows[0]["passed"] is True, rows[0]
    # The new text exists only in the clone's parser, so the table came from the clone and not from REPO_ROOT's install.
    assert readme.read_text(encoding="utf-8") == committed.replace(OLD_HELP, NEW_HELP, 1)
    gate = subprocess.run(
        ["uv", "run", "--frozen", "python", "-m", "pytest", "-q", GATE_TEST],
        cwd=clone, env=env, capture_output=True, text=True,
    )
    assert gate.returncode == 0, gate.stdout[-2000:]
