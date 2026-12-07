"""The repository's own `.agent-render`: which paths trigger the README Commands re-render."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.render_on_touch import RULES_FILE, parse_render_rules, triggered

TOOLS = "src/tools/agent_tools/"
GLOBS = [f"{TOOLS}cli.py", f"{TOOLS}cli_*.py", f"{TOOLS}*_cli.py", f"{TOOLS}commands.py"]


def committed_rules() -> list[tuple[str, str]]:
    return parse_render_rules((Path(__file__).parents[3] / RULES_FILE).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "path",
    [f"{TOOLS}cli.py", f"{TOOLS}cli_route.py", f"{TOOLS}worker_cli.py", f"{TOOLS}inbox_cli.py", f"{TOOLS}commands.py"],
)
def test_a_cli_parser_module_triggers_the_render_command_once(path: str):
    rules = committed_rules()
    assert triggered(rules, [path]) == [rules[0][1]]
    assert "devtools commands render" in rules[0][1]


@pytest.mark.parametrize(
    "path",
    [f"{TOOLS}doctor.py", "src/tools/tests/test_cli_route.py", "src/graphs/harness/cli_run_graph.py", "README.md"],
)
def test_a_path_that_does_not_feed_the_command_table_triggers_nothing(path: str):
    assert triggered(committed_rules(), [path]) == []


def test_the_four_globs_are_separate_rules_sharing_one_command():
    rules = committed_rules()
    assert [glob for glob, _ in rules] == GLOBS
    assert len({command for _, command in rules}) == 1


def test_several_matching_modules_run_the_shared_command_once():
    paths = [f"{TOOLS}cli.py", f"{TOOLS}cli_route.py", f"{TOOLS}worker_cli.py", f"{TOOLS}commands.py"]
    assert len(triggered(committed_rules(), paths)) == 1
