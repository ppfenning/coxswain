"""Pure decision helpers for an empty build that came from a stale base. No I/O, git, clock or store."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from typing import NamedTuple

from core.jsontypes import is_list, is_mapping
from graphs.delivery.repo_layout import foreign_repo

_NEW_MARKER = "(new)"

# Not preceded by a path character, so the tail of an absolute path or a URL never starts a match.
_BODY_PATH = re.compile(r"(?<![\w./~:-])[\w.-]+(?:/[\w.-]*[\w-])+")
_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]*$")


def _is_relative(path: str) -> bool:
    return bool(path) and not path.startswith(("/", "~"))


def _body_paths(body: str) -> tuple[str, ...]:
    """Directory-and-extension paths in prose; one followed by `(new)` is a file the ticket creates, so it is skipped."""
    return tuple(
        m.group(0)
        for m in _BODY_PATH.finditer(body)
        if _EXTENSION.search(m.group(0)) and not body[m.end() :].lstrip(" ").startswith(_NEW_MARKER)
    )


def ticket_paths(surfaces: Sequence[str], body: str) -> tuple[str, ...]:
    """Repository files the ticket names, sorted. A surface marked `(new)` is not named; absolute paths and duplicates are dropped."""
    from_surfaces = tuple(s.strip().rstrip("/") for s in surfaces if not s.strip().endswith(_NEW_MARKER))
    return tuple(sorted({p for p in (*from_surfaces, *_body_paths(body)) if _is_relative(p)}))


def missing_paths(named: Iterable[str], tree: Collection[str]) -> tuple[str, ...]:
    """The named paths absent from `tree`, sorted. A directory with a tree path under it is present."""
    return tuple(
        sorted({p for p in named if p not in tree and not any(t.startswith(f"{p.rstrip('/')}/") for t in tree)})
    )


def split_by_default(missing: Iterable[str], default_tree: Collection[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The missing paths split, sorted, as (the default branch has them, it lacks them too). A directory counts as held by a path under it."""
    wanted = tuple(missing)
    absent = missing_paths(wanted, default_tree)
    return tuple(sorted(set(wanted) - set(absent))), absent


def is_patch_empty(failure: str) -> bool:
    """True for the runner's `patch_empty` failure; `patch_outside_scratch` is a different fault."""
    return "patch_empty" in failure and "patch_outside_scratch" not in failure


def stale_base_reason(task: str, missing: Iterable[str]) -> str:
    """The quarantine reason: every missing path, sorted, and why the build produced nothing."""
    return f"{task}: the build base predates files the ticket needs: {', '.join(sorted(set(missing)))}"


# Must equal `harness.cause_rule._WRONG_REPOSITORY_PREFIX`, which imports nothing from here.
WRONG_REPOSITORY_PREFIX = "wrong repository:"


def wrong_repository(missing: Iterable[str], own_key: str | None) -> str | None:
    """The one other known repository every missing path belongs to; None when the paths are mixed, unknown or own."""
    paths = tuple(missing)
    if own_key is None or not paths:
        return None
    homes = {foreign_repo(p, own_key) for p in paths}
    return next(iter(homes)) if len(homes) == 1 and None not in homes else None


def wrong_repository_reason(task: str, missing: Iterable[str], repo: str) -> str:
    """The quarantine reason for a ticket whose missing files all live in another repository: the ticket's fault."""
    return f"{WRONG_REPOSITORY_PREFIX} {task} names {', '.join(sorted(set(missing)))}, which belong to {repo}, not this repository"


# The CLI a ticket's backticked commands start with.
_PROGRAM = "cox"
_BACKTICKED = re.compile(r"`([^`\n]+)`")
_COMMAND_WORD = re.compile(r"[a-z][a-z0-9_-]*")


def command_phrases(body: str) -> tuple[str, ...]:
    """Backticked phrases of two or more lowercase words that start with the program name, sorted and unique."""
    found = {
        " ".join(words)
        for words in (m.group(1).split() for m in _BACKTICKED.finditer(body))
        if len(words) >= 2 and words[0] == _PROGRAM and all(_COMMAND_WORD.fullmatch(w) for w in words)
    }
    return tuple(sorted(found))


# A sentence that opens a command with one of these words, or a `(new)` after it, adds the command: the base lacks it by design.
_ADDING = re.compile(r"\b(?:add|adds|adding|create|creates|creating|introduce|introduces|implement|implements|new)\b", re.I)
_SENTENCE_END = re.compile(r"[.!?;\n]\s")


def _is_added(body: str, match: re.Match[str]) -> bool:
    lead = _SENTENCE_END.split(body[: match.start()])[-1]
    return bool(_ADDING.search(lead)) or body[match.end() :].startswith(" (new)")


def used_commands(body: str) -> tuple[str, ...]:
    """The command phrases the task uses: those with an occurrence no adding verb or `(new)` marker covers.

    A phrase the ticket only adds ("Add `cox x y` to the installer") is absent from its base on purpose, so it is
    not a missing target; a phrase the ticket relies on is.
    """
    phrases = set(command_phrases(body))
    used = {
        phrase
        for m in _BACKTICKED.finditer(body)
        if (phrase := " ".join(m.group(1).split())) in phrases and not _is_added(body, m)
    }
    return tuple(sorted(used))


_QUOTE = r"""["']"""


def _registration_pattern(word: str, parent: str | None) -> re.Pattern[str]:
    """A line that registers `word` as a command: an `add_parser("<word>")` call, a `name="<word>"` group, or a table row.

    A row names its parent next to it, `"<word>", "<parent>"`. The first word of a command has no parent, so a row
    that lists it as the parent of some child, `"<child>", "<word>"`, registers it. A quoted word in an argv list or
    an assertion matches none of these.
    """
    quoted = f"{_QUOTE}{re.escape(word)}{_QUOTE}"
    call = rf"(?:add_parser\(\s*|\bname\s*=\s*){quoted}"
    row = rf"{quoted}\s*,\s*{_QUOTE}{re.escape(parent)}{_QUOTE}" if parent else rf"{_QUOTE}[\w-]+{_QUOTE}\s*,\s*{quoted}"
    return re.compile(rf"(?<![\w-])(?:{call}|{row})(?![\w-])")


# Lines a command's next word may sit after the previous one. Words registered further apart than this belong to
# unrelated registrations that happen to share a table.
_REGISTRATION_WINDOW = 40


def _file_holds(words: Sequence[str], lines: Iterable[tuple[int, str]]) -> bool:
    """True when each word is registered on or within `_REGISTRATION_WINDOW` lines after the previous word's line.

    Only a registration form counts (see `_registration_pattern`); the same word in prose, a docstring, an argv list
    or an assertion does not.
    """
    rows = tuple(lines)
    reach: tuple[int, ...] | None = None
    for index, word in enumerate(words):
        pattern = _registration_pattern(word, words[index - 1] if index else None)
        hits = tuple(n for n, text in rows if pattern.search(text))
        reach = tuple(n for n in hits if reach is None or any(0 <= n - p <= _REGISTRATION_WINDOW for p in reach))
        if not reach:
            return False
    return True


def missing_commands(phrases: Iterable[str], lines: Iterable[tuple[str, int, str]]) -> tuple[str, ...]:
    """The phrases no file holds. `lines` are (path, line number, text) triples.

    A file holds a phrase when it registers every word after the program name, in order, each within a short window
    of the one before; prose, docstrings and quoted words in argv lists do not count. Nested commands are registered
    on nearby lines (`add_parser("host")`, then `add_parser("beat")`).
    """
    by_file: dict[str, list[tuple[int, str]]] = {}
    for path, number, text in lines:
        by_file.setdefault(path, []).append((number, text))
    return tuple(
        sorted({p for p in phrases if not any(_file_holds(p.split()[1:], rows) for rows in by_file.values())})
    )


class TableRow(NamedTuple):
    """One row of a CLI's command table: its name, the group it is filed under, and the rows nested under it.

    A nested row's `group` names the root group, not the row above it (the `epic` row of `cox route launch epic`
    reads group `route`), so nesting is read from `subcommands` alone, never from `group`.
    """

    name: str
    group: str
    subcommands: tuple[TableRow, ...] = ()


# (group name, the group's rows) pairs, in table order: `agent_tools.cli.COMMAND_TABLE` as plain data.
CommandTable = tuple[tuple[str, tuple[TableRow, ...]], ...]


def command_in_table(table: CommandTable, words: Sequence[str]) -> bool:
    """True when `words` (the phrase after the program name) is a path of the table: a group, then a row of that
    group, then a row nested in that row's `subcommands`, level by level."""
    if not words:
        return False
    rows: tuple[TableRow, ...] | None = None
    for name, group_rows in table:
        if name == words[0]:
            rows = (*(rows or ()), *group_rows)
    if rows is None:
        return False
    for word in words[1:]:
        row = next((r for r in rows if r.name == word), None)
        if row is None:
            return False
        rows = row.subcommands
    return True


def absent_from_table(phrases: Iterable[str], table: CommandTable) -> tuple[str, ...]:
    """The phrases whose words after the program name are no path of `table`, sorted and unique."""
    return tuple(sorted({p for p in phrases if not command_in_table(table, p.split()[1:])}))


def _table_row(raw: object) -> TableRow | None:
    if not is_mapping(raw):
        return None
    name, group, nested = raw.get("name"), raw.get("group"), raw.get("subcommands", [])
    if not isinstance(name, str) or not isinstance(group, str) or not is_list(nested):
        return None
    children = tuple(_table_row(n) for n in nested)
    kept = tuple(c for c in children if c is not None)
    return TableRow(name, group, kept) if len(kept) == len(children) else None


def parse_command_table(raw: object) -> CommandTable | None:
    """The table from its JSON form, `[[group, [{"name", "group", "subcommands": [...]}, ...]], ...]`; None when
    any part has another shape."""
    if not is_list(raw):
        return None
    table: list[tuple[str, tuple[TableRow, ...]]] = []
    for entry in raw:
        if not is_list(entry) or len(entry) != 2 or not isinstance(entry[0], str) or not is_list(entry[1]):
            return None
        rows = tuple(_table_row(r) for r in entry[1])
        kept = tuple(r for r in rows if r is not None)
        if len(kept) != len(rows):
            return None
        table.append((entry[0], kept))
    return tuple(table)


_GREP_PREFIX = "HEAD:"


def grep_lines(output: str) -> tuple[tuple[str, int, str], ...]:
    """(path, line number, text) triples of `git grep -n <pattern> HEAD` output, whose lines read `HEAD:<path>:<n>:<text>`."""
    fields = (line.removeprefix(_GREP_PREFIX).split(":", 2) for line in output.splitlines())
    triples = (f for f in fields if len(f) == 3 and f[1].isdigit())
    return tuple((path, int(number), text) for path, number, text in triples)


# Must equal `harness.cause_rule._MISSING_TARGET_PREFIX`, which imports nothing from here.
MISSING_TARGET_PREFIX = "missing target:"


def missing_target_reason(task: str, paths: Iterable[str], commands: Iterable[str]) -> str:
    """The quarantine reason for a ticket that names files or commands the base lacks: the ticket's fault."""
    named = (*sorted(set(paths)), *sorted(set(commands)))
    return f"{MISSING_TARGET_PREFIX} {task} names {', '.join(named)}, which the build base does not have"
