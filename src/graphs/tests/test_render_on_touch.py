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


RENDER_COMMAND = 'PYTHONPATH="$PWD" uv run --frozen python -m devtools commands render'
COMMITTED_RULES_TEXT = (Path(__file__).resolve().parents[3] / ".agent-render").read_text(encoding="utf-8")


def test_the_committed_rules_map_cli_parser_paths_to_the_readme_render():
    rules = parse_render_rules(COMMITTED_RULES_TEXT)
    assert triggered(rules, ["src/tools/agent_tools/dash_cli.py"]) == [RENDER_COMMAND]
    assert triggered(rules, ["src/tools/agent_tools/cli.py"]) == [RENDER_COMMAND]
    assert triggered(rules, ["src/tools/agent_tools/cli_tables_route.py"]) == [RENDER_COMMAND]
    assert triggered(rules, ["src/tools/agent_tools/commands.py"]) == [RENDER_COMMAND]


def test_the_committed_rules_leave_unrelated_paths_alone():
    rules = parse_render_rules(COMMITTED_RULES_TEXT)
    assert triggered(rules, ["docs/index.md"]) == []
    assert triggered(rules, ["src/graphs/harness/epic_build.py"]) == []
    assert triggered(rules, ["src/tools/tests/test_cli_route.py"]) == []
    assert triggered(rules, ["src/tools/agent_tools/cli_notes.txt"]) == []


def test_the_committed_rule_runs_when_a_patch_changes_a_cli_parser(tmp_path: Path):
    rules_text = COMMITTED_RULES_TEXT.replace(RENDER_COMMAND, "echo rendered > rendered.txt")
    repo = repo_with_change(tmp_path, rules_text, "src/tools/agent_tools/x_cli.py")
    rows = render_for_patch(repo, "base", {"PATH": "/usr/bin:/bin"})
    assert [row["name"] for row in rows] == ["echo rendered > rendered.txt"]
    assert (repo / "rendered.txt").read_text(encoding="utf-8") == "rendered\n"


REPO_ROOT = Path(__file__).resolve().parents[3]


def test_the_real_render_command_rewrites_a_stale_readme_block_in_a_linked_clone(tmp_path: Path):
    """The committed rule's real command, under a linked `.venv` like a lane worktree, restores a stale Commands block."""
    if shutil.which("uv") is None or not (REPO_ROOT / ".venv").is_dir():
        pytest.skip("needs uv and the checkout's .venv, as a lane worktree has")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(REPO_ROOT), str(clone)], check=True, capture_output=True)
    (clone / ".venv").symlink_to(REPO_ROOT / ".venv")
    readme = clone / "src" / "tools" / "README.md"
    committed = readme.read_text(encoding="utf-8")
    begin = committed.index("commands:begin")
    readme.write_text(committed[:begin] + committed[begin:].replace("\ncox ", "\ncox STALE ", 1), encoding="utf-8")
    assert readme.read_text(encoding="utf-8") != committed
    git(clone, "commit", "-qam", "stale readme")
    git(clone, "tag", "base")
    parser = clone / "src" / "tools" / "agent_tools" / "cli.py"
    parser.write_text(parser.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    git(clone, "commit", "-qam", "touch the parser")
    env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}

    rows = render_for_patch(clone, "base", env)

    assert [row["name"] for row in rows] == [RENDER_COMMAND]
    assert rows[0]["passed"] is True, rows[0]
    assert readme.read_text(encoding="utf-8") == committed
