"""The pre-build needs check: what a ticket says an earlier phase left on the base must be on the base.

Pure. `defined` is the callable `ticket_lookups` returns: `defined(name)` gives the paths that define `name` on the
commit, empty when none does, and raises LookupUnavailable when the tree cannot be read.

The rule: a sentence that names an earlier phase holds every backticked name in it to the base, except a name the task
creates. A name is created when `add`, `adds` or `new` stands between it and the previous backticked name (or the start
of the sentence), or when ` (new)` follows it. `added` is not `add`: "p1 added `x`" still holds `x` to the base.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence

__all__ = ["missing_dependencies"]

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
# Wording that says the task itself creates the next backticked name; `added` is deliberately not matched.
_NEW_MARKER = re.compile(r"\b(?:adds?|new)\b", re.IGNORECASE)


def _sentences(task: Mapping[str, object]) -> list[str]:
    text = "\n".join(str(task.get(key) or "") for key in ("title", "body"))
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _is_path(token: str) -> bool:
    return _BACKTICKED_PATH.fullmatch(token.removesuffix(" (new)")) is not None


def _created(sentence: str) -> list[bool]:
    """For each backticked token in order: True when the task creates it (see the module docstring)."""
    ticks = list(_TICKS.finditer(sentence))
    starts = [0] + [m.end() for m in ticks[:-1]]
    return [
        _NEW_MARKER.search(sentence[start : m.start()]) is not None or sentence[m.end() :].startswith(" (new)")
        for start, m in zip(starts, ticks)
    ]


def _named(sentence: str) -> tuple[list[str], list[str]]:
    """The identifiers and the file paths a sentence names, each once, in the order written.

    An identifier the task creates is left out; a path is always kept.
    """
    ticked = [t.strip() for t in _TICKS.findall(sentence)]
    plain = _TICKS.sub(" ", sentence)
    paths = [t.removesuffix(" (new)") for t in ticked if _is_path(t)]
    paths += [m.group(1).rstrip(".,;:") for m in _PLAIN_PATH.finditer(plain)]
    names = [
        t.removesuffix("()")
        for t, created in zip(ticked, _created(sentence))
        if not created and not _is_path(t) and _IDENTIFIER.fullmatch(t) and not _PHASE_TAG.fullmatch(t)
    ]
    return list(dict.fromkeys(names)), list(dict.fromkeys(paths))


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
    found = [(n, _where(n, defined, mentioned)) for n in names]
    wrong = [(n, where) for n, where in found if not _defined_as_named(where, paths)]
    return absent + [_not_defined(n, where, paths) for n, where in wrong]


def _where(
    name: str, defined: Callable[[str], Sequence[str]], mentioned: Callable[[str], Sequence[str]]
) -> tuple[str, ...]:
    """Paths that define `name`; when none does, the paths that merely mention it (a state string, a key, a field)."""
    found = tuple(defined(name))
    return found if found else tuple(mentioned(name))


def _defined_as_named(where: Sequence[str], paths: Sequence[str]) -> bool:
    return bool(where) if not paths else any(_is_file(w, p) for w in where for p in paths)


def _not_defined(name: str, where: Sequence[str], paths: Sequence[str]) -> str:
    named = f" in {', '.join(f'`{p}`' for p in paths)}" if paths else " anywhere"
    elsewhere = f"; it is defined in {', '.join(f'`{w}`' for w in where)}" if where else ""
    return f"`{name}` is named as already on the phase base but is not defined{named}{elsewhere}"


def _no_mentions(_name: str) -> tuple[str, ...]:
    return ()


def _names_earlier(sentence: str, own_phase: str) -> bool:
    """True when the sentence, ignoring backticks and the task's own phase tag, says the thing came from before."""
    text = _TICKS.sub(" ", sentence)
    text = re.sub(rf"\b{re.escape(own_phase)}\b", " ", text, flags=re.IGNORECASE) if own_phase else text
    return _EARLIER.search(text) is not None


def missing_dependencies(
    task: Mapping[str, object],
    base_paths: frozenset[str],
    defined: Callable[[str], Sequence[str]],
    mentioned: Callable[[str], Sequence[str]] = _no_mentions,
    own_phase: str = "",
) -> list[str]:
    """One sentence per dependency an earlier phase is said to have left that the phase base does not hold.

    Only a sentence that names an earlier phase is read. Its backticked identifiers must be defined in the file it
    names, or anywhere on the base when it names none; its paths must be in `base_paths`. A name the task creates is
    not checked: one after `add`, `adds` or `new` since the previous backticked name, or followed by ` (new)`;
    `added` does not count. A name is present when
    `defined` finds it or, failing that, `mentioned` does. `own_phase` is the task's own tag (`p2`): naming it is not
    naming an earlier phase. A sentence naming neither yields nothing. May raise LookupUnavailable from `defined`.
    """
    earlier = (s for s in _sentences(task) if _names_earlier(s, own_phase))
    return list(dict.fromkeys(f for s in earlier for f in _sentence_findings(s, base_paths, defined, mentioned)))
