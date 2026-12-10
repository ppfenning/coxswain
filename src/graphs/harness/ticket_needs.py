"""The pre-build needs check: what a ticket says an earlier phase left on the base must be on the base.

Pure. `defined` is the callable `ticket_lookups` returns: `defined(name)` gives the paths that define `name` on the
commit, empty when none does, and raises LookupUnavailable when the tree cannot be read. `mentioned(name)` gives the
paths where `name` stands as a quoted string literal (see `quoted_in`), which is how a state is present.

The rule: a sentence that names an earlier phase holds every name in it to the base, except a name the task creates.
A name is a backticked identifier, a quoted word next to `state`, `states` or `status` (`a "removed" state`), or a
snake_case phrase or one with two hyphens or more before `function` or `method` (`finish-as-removed function`, read as
`finish_as_removed` or `finish_removed`). A quoted word alone (`"TODO"`) and a phrase with one hyphen
(`read-only function`, `built-in function`) are prose, not names. A named file, backticked
or a bare path with a directory, must be on the base. A name is held to a file only when the sentence ties it there
(`X` in, to or from `path`, or `path`'s `X`) and no use, call or import comes before it since the previous mention;
otherwise it need only be defined anywhere on the base. A state is present
only where `defined` finds it or where it stands as a quoted literal; a bare mention proves nothing. A name is created
when `add`, `adds` or `new` stands between it and the previous name or file (or the start of the sentence), or when
` (new)` follows it. `added` is not `add`: "p1 added `x`" still holds `x` to the base. Ordinary prose words are never
names.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import NamedTuple

__all__ = ["missing_dependencies", "quoted_in"]

_EXTENSIONS = "py|rs|go|js|jsx|ts|tsx|mjs|cjs|md|rst|txt|toml|yaml|yml|json|sh|lock|snap"
# Wording that says the thing came from before this task's phase.
_EARLIER = re.compile(
    r"\b(earlier|previous|prior)\s+phases?\b|\bp\d+\b|\balready\s+added\b|\bwas\s+added\s+by\b", re.IGNORECASE
)
# A semicolon ends a clause too, so "p1 added `a`; add `b`" does not hold the task's own `b` to the earlier phase.
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+(?=\S)|\n+")
_TICKS = re.compile(r"`([^`\n]+)`")
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*(?:\(\))?")
_BACKTICKED_PATH = re.compile(rf"(?:[\w.-]+/)*[\w-]+\.(?:{_EXTENSIONS})")
# Outside backticks only a path with a directory counts, so a word such as Node.js is never read as a file.
_PLAIN_PATH = re.compile(rf"(?<![\w/.-])((?:[\w.-]+/)+[\w-]+\.(?:{_EXTENSIONS}))(?![\w/-])")
_PHASE_TAG = re.compile(r"p\d+", re.IGNORECASE)
# Wording that says the task itself creates the next name; `added` is deliberately not matched.
_NEW_MARKER = re.compile(r"\b(?:adds?|new)\b", re.IGNORECASE)
# The same, said after the name: `the "removed" state is what this task adds`.
_TASK_CREATES = re.compile(r"\bthis\s+task\s+(?:adds?|creates?)\b", re.IGNORECASE)
# A word in quotes. The single-quote form needs a non-word before it, so p1's is never a quote. It is a state name only
# when `state`, `states` or `status` stands next to it (see `_beside_state_word`); `p1 wrote "TODO"` names nothing.
_QUOTED = re.compile(r"\"([A-Za-z_]\w*)\"|(?<!\w)'([A-Za-z_]\w*)'(?!\w)")
_STATE_BEFORE = re.compile(r"\b(?:states?|status)\s*$", re.IGNORECASE)
_STATE_AFTER = re.compile(r"\s*(?:states?|status)\b", re.IGNORECASE)
# A token before `function` or `method`. It is a function name only when snake_case or with two hyphens or more
# (`finish-as-removed`), so `read-only function` and `built-in function` name nothing.
_FUNCTION_PHRASE = re.compile(r"(?<![\w-])([A-Za-z]\w*(?:[-_]\w+)+)\s+(?:function|method)\b", re.IGNORECASE)
_FILLER = frozenset({"a", "an", "as", "of", "the", "to"})
# A path ties the names before it when in, to or from stands right in front of it; `f`'s `x` ties `x` to `f`.
_TIES_BEFORE = re.compile(r"\b(?:in|to|from)\s+$", re.IGNORECASE)
_POSSESSIVE = re.compile(r"'s\s+")
# A verb that says the task uses the name, so a path after it is where the task works, not where the name lives.
_CONSUMER = re.compile(r"\b(?:use|uses|using|call|calls|calling|import|imports)\b", re.IGNORECASE)


class _Mention(NamedTuple):
    start: int
    end: int
    names: tuple[str, ...]  # spellings that would satisfy the mention; empty when it is not a name
    path: str | None


class _PathAt(NamedTuple):
    start: int
    end: int
    path: str


def _sentences(task: Mapping[str, object]) -> list[str]:
    text = "\n".join(str(task.get(key) or "") for key in ("title", "body"))
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _is_path(token: str) -> bool:
    return _BACKTICKED_PATH.fullmatch(token.removesuffix(" (new)")) is not None


def _spellings(phrase: str) -> tuple[str, ...]:
    """A hyphenated phrase as identifiers: all words joined, and the words minus fillers joined."""
    words = [w for w in re.split(r"[-_]", phrase) if w]
    kept = [w for w in words if w.lower() not in _FILLER]
    return tuple(dict.fromkeys(["_".join(words), "_".join(kept)]))


def _is_compound_name(phrase: str) -> bool:
    return "_" in phrase or phrase.count("-") >= 2


def _beside_state_word(text: str, start: int, end: int) -> bool:
    return _STATE_BEFORE.search(text[:start]) is not None or _STATE_AFTER.match(text, end) is not None


def _tick_path(token: str) -> str | None:
    return token.removesuffix(" (new)") if _is_path(token) else None


def _tick_names(token: str) -> tuple[str, ...]:
    ok = not _is_path(token) and _IDENTIFIER.fullmatch(token) and not _PHASE_TAG.fullmatch(token)
    return (token.removesuffix("()"),) if ok else ()


def _mentions(sentence: str) -> list[_Mention]:
    """Every backticked token, quoted word and function phrase of the sentence, in the order written."""
    ticked = [
        _Mention(m.start(), m.end(), _tick_names(m.group(1).strip()), _tick_path(m.group(1).strip()))
        for m in _TICKS.finditer(sentence)
    ]
    masked = _TICKS.sub(lambda m: " " * len(m.group()), sentence)
    quoted = [
        _Mention(m.start(), m.end(), () if _PHASE_TAG.fullmatch(word) else (word,), None)
        for m in _QUOTED.finditer(masked)
        if _beside_state_word(masked, m.start(), m.end())
        for word in [m.group(1) or m.group(2)]
    ]
    phrases = [
        _Mention(m.start(), m.end(), _spellings(m.group(1)), None)
        for m in _FUNCTION_PHRASE.finditer(masked)
        if _is_compound_name(m.group(1))
    ]
    return sorted(ticked + quoted + phrases, key=lambda m: m.start)


def _is_plain_word(mention: _Mention, sentence: str) -> bool:
    """True for a backticked all-lowercase single word (`main`, `pytest`): a branch or command as often as a name."""
    token = sentence[mention.start : mention.end].strip("`").strip()
    return mention.start < mention.end and sentence[mention.start] == "`" and token.islower() and token.isalpha()


def _created(sentence: str, mentions: Sequence[_Mention]) -> list[bool]:
    """For each mention in order: True when the task creates it (see the module docstring)."""
    starts = [0] + [m.end for m in mentions[:-1]]
    after = [m.start for m in mentions[1:]] + [len(sentence)]
    return [
        _NEW_MARKER.search(sentence[start : m.start]) is not None
        or sentence[m.end :].startswith(" (new)")
        or _TASK_CREATES.search(sentence[m.end : stop]) is not None
        for start, m, stop in zip(starts, mentions, after)
    ]


def _path_spans(sentence: str, mentions: Sequence[_Mention]) -> list[_PathAt]:
    ticked = [_PathAt(m.start, m.end, m.path) for m in mentions if m.path]
    masked = _TICKS.sub(lambda m: " " * len(m.group()), sentence)
    plain = [_PathAt(m.start(1), m.end(1), m.group(1)) for m in _PLAIN_PATH.finditer(masked)]
    return ticked + plain


def _pinned(sentence: str, mention: _Mention, since: int, spans: Sequence[_PathAt]) -> tuple[str, ...]:
    """The paths the sentence ties `mention` to; none when a consuming verb stands before it since `since`."""
    if _CONSUMER.search(sentence[since : mention.start]):
        return ()
    after = min((s for s in spans if s.start >= mention.end), key=lambda s: s.start, default=None)
    before = max((s for s in spans if s.end <= mention.start), key=lambda s: s.end, default=None)
    tied_after = [after.path] if after and _TIES_BEFORE.search(sentence[: after.start]) else []
    tied_before = [before.path] if before and _POSSESSIVE.fullmatch(sentence[before.end : mention.start]) else []
    return tuple(dict.fromkeys(tied_after + tied_before))


def _named(sentence: str) -> tuple[list[tuple[tuple[str, ...], tuple[str, ...]]], list[str]]:
    """The names with the paths each is tied to, and the file paths a sentence names, each once, in order.

    A name is a tuple of acceptable spellings. A name the task creates is left out; a path is always kept.
    """
    mentions = _mentions(sentence)
    spans = _path_spans(sentence, mentions)
    since = [0] + [m.end for m in mentions[:-1]]
    names = [
        (m.names, _pinned(sentence, m, start, spans))
        for m, created, start in zip(mentions, _created(sentence, mentions), since)
        if m.names and not created and not (_is_plain_word(m, sentence) and not spans)
    ]
    return list(dict.fromkeys(names)), list(dict.fromkeys(s.path for s in spans))


def quoted_in(name: str, hits: Iterable[tuple[str, int, str]]) -> tuple[str, ...]:
    """The sorted paths with a hit (path, line, text) where `name` stands as a quoted string literal."""
    literals = (f'"{name}"', f"'{name}'")
    return tuple(sorted({path for path, _, text in hits if any(lit in text for lit in literals)}))


def _on_base(path: str, base_paths: frozenset[str]) -> bool:
    return path in base_paths or (("/" not in path) and any(p.endswith(f"/{path}") for p in base_paths))


def _is_file(candidate: str, named: str) -> bool:
    return candidate == named or candidate.endswith(f"/{named}")


def _sentence_findings(
    sentence: str,
    base_paths: frozenset[str],
    defined: Callable[[str], Sequence[str]],
    mentioned: Callable[[str], Sequence[str]],
) -> list[str]:
    names, paths = _named(sentence)
    absent = [f"`{p}` is named as present on the phase base but is not there" for p in paths if not _on_base(p, base_paths)]
    found = [(n, tied, _where(n, defined, mentioned)) for n, tied in names]
    wrong = [(n, tied, where) for n, tied, where in found if not _defined_as_named(where, tied)]
    return absent + [_not_defined(n, where, tied) for n, tied, where in wrong]


def _where(
    spellings: Sequence[str], defined: Callable[[str], Sequence[str]], mentioned: Callable[[str], Sequence[str]]
) -> tuple[str, ...]:
    """Paths that define any spelling; when none does, the paths where one stands as a quoted literal (a state)."""
    found = tuple(p for s in spellings for p in defined(s))
    return found if found else tuple(p for s in spellings for p in mentioned(s))


def _defined_as_named(where: Sequence[str], tied: Sequence[str]) -> bool:
    return bool(where) if not tied else any(_is_file(w, p) for w in where for p in tied)


def _not_defined(spellings: Sequence[str], where: Sequence[str], tied: Sequence[str]) -> str:
    name = "` or `".join(spellings)
    named = f" in {', '.join(f'`{p}`' for p in tied)}" if tied else " anywhere"
    elsewhere = f"; it is defined in {', '.join(f'`{w}`' for w in where)}" if where else ""
    return f"`{name}` is named as already on the phase base but is not defined{named}{elsewhere}"


def _names_earlier(sentence: str, own_phase: str) -> bool:
    """True when the sentence, ignoring backticks and the task's own phase tag, says the thing came from before."""
    text = _TICKS.sub(" ", sentence)
    text = re.sub(rf"\b{re.escape(own_phase)}\b", " ", text, flags=re.IGNORECASE)
    return _EARLIER.search(text) is not None


def missing_dependencies(
    task: Mapping[str, object],
    base_paths: frozenset[str],
    defined: Callable[[str], Sequence[str]],
    mentioned: Callable[[str], Sequence[str]],
    own_phase: str,
) -> list[str]:
    """One sentence per dependency an earlier phase is said to have left that the phase base does not hold.

    Only a sentence that names an earlier phase is read. Its names (backticked identifiers, quoted state words,
    snake_case or two-hyphen function phrases) must be defined anywhere on the base or stand there as a quoted literal,
    and in the file the sentence ties it to (`X` in, to or from `path`; `path`'s `X`) when it does; its paths must be
    in `base_paths`. A name the task creates is not
    checked: one after `add`, `adds` or `new` since the previous name, or followed by ` (new)`; `added` does not
    count. `own_phase` is the task's own tag (`p2`): naming it is not naming an earlier phase. May raise
    LookupUnavailable from `defined`.
    """
    earlier = (s for s in _sentences(task) if _names_earlier(s, own_phase))
    return list(dict.fromkeys(f for s in earlier for f in _sentence_findings(s, base_paths, defined, mentioned)))
