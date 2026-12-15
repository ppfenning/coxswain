"""Re-run a repo's render commands when a patch touches the paths they render from.

The builder's sandbox cannot run a render command, so the lane runs it. A repo-root `.agent-render` file holds one
rule per line, `<glob> => <command>`. The parse and the trigger test are pure; `render_for_patch` is the one edge.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path

from harness.checks import run_checks
from harness.epic_context import git_raw

RULES_FILE = ".agent-render"
SEPARATOR = " => "


def parse_render_rules(text: str) -> list[tuple[str, str]]:
    """`(glob, command)` per rule line. Blank lines, `#` lines and lines with no ' => ' or an empty side are dropped."""
    pairs = (line.strip().partition(SEPARATOR) for line in text.splitlines() if not line.lstrip().startswith("#"))
    return [(glob.strip(), command.strip()) for glob, sep, command in pairs if sep and glob.strip() and command.strip()]


def triggered(rules: Sequence[tuple[str, str]], paths: Sequence[str]) -> list[str]:
    """The commands of every rule whose glob matches at least one path, in file order, each command once.

    A glob is matched with `fnmatchcase` against the whole repository-relative path, so `*` also crosses `/`.
    """
    matching = [command for glob, command in rules if any(fnmatchcase(path, glob) for path in paths)]
    return list(dict.fromkeys(matching))


def render_for_patch(worktree: Path, base_ref: str, env: Mapping[str, str] | None) -> list[dict[str, object]]:
    """Run each render command the patch triggers in `worktree` and return the check rows it ran.

    The patch is what HEAD changes against `base_ref`. No `.agent-render`, no changed path, or no matching rule
    runs nothing. A failing command is a failed row, not an exception: the caller treats rows as evidence.
    """
    rules_path = worktree / RULES_FILE
    if not rules_path.is_file():
        return []
    try:
        rules = parse_render_rules(rules_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []
    ok, listing = git_raw("-C", str(worktree), "diff", "--name-only", base_ref, "HEAD")
    commands = triggered(rules, listing.splitlines()) if ok else []
    return [dict(row) for row in run_checks(worktree, [{"name": c, "cmd": c} for c in commands], env=env)]
