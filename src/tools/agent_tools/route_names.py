"""Pure. A names rule over the texts of a filing, modelled on `names_rule` of `.github/check_clean.py`.

Each line is searched with the deny regex and the matched text is the name. This reports every match on a line, where
`check_clean.py` reports the first: a replacement needs them all, so the words listed here are a superset of the ones it
flags. The `clean: allow` line marker is not honoured: it belongs to repo files, not to tickets. An empty pattern turns
the rule off, and `skipped_notice` says so, as `check_clean.py` does.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence


def _letters(n: int) -> str:
    """Bijective base 26 of `n >= 1`: 1 is a, 26 is z, 27 is aa."""
    return "" if n == 0 else _letters((n - 1) // 26) + chr(ord("a") + (n - 1) % 26)


def placeholder_for(index: int) -> str:
    """The placeholder for the name at zero-based `index` in the sorted names: host-a, host-b, ..., host-z, host-aa."""
    return f"host-{_letters(index + 1)}"


def skipped_notice(pattern: str) -> str | None:
    """The line saying the names rule is off when `pattern` is empty, else None."""
    return None if pattern else "names rule skipped: COXSWAIN_CLEAN_DENY is not set"


def bad_pattern(pattern: str) -> str | None:
    """The refusal line when `pattern` does not compile, else None."""
    try:
        re.compile(pattern)
    except re.error as error:
        return f"the deny pattern is not a usable regex ({error}); nothing was filed"
    return None


def matched_names(pattern: str, text: str) -> list[str]:
    """The distinct non-empty texts `pattern` matches, searched line by line, sorted. Raises `re.error` on a bad pattern."""
    if not pattern:
        return []
    deny = re.compile(pattern)
    return sorted({hit.group(0) for line in text.splitlines() for hit in deny.finditer(line) if hit.group(0)})


def replace_names(pattern: str, mapping: Mapping[str, str], text: str) -> str:
    """`text` with each name in `mapping` replaced by its placeholder. A bad pattern raises `re.error`: check `bad_pattern` first."""
    deny = re.compile(pattern)
    return "".join(deny.sub(lambda hit: mapping.get(hit.group(0), hit.group(0)), line) for line in text.splitlines(keepends=True))


def gate(
    pattern: str, texts: Sequence[tuple[str, str | None]], replace: bool, flag_offered: bool = True,
) -> tuple[list[str | None], list[tuple[str, str]], str | None]:
    """The texts to file, the (name, placeholder) pairs replaced, and the one refusal line or None.

    `texts` are (label, text) pairs; a text of None is not given and stays None. The names found across all the given
    texts are sorted and numbered host-a, host-b and so on, so one name takes one placeholder in every text of this
    filing. The numbering depends on which names this filing holds: the same name can take another placeholder in a later
    filing or edit. A bad pattern refuses whatever `replace` says. Without `replace` the refusal names the words and,
    when `flag_offered`, the flag that would replace them."""
    kept = [text for _, text in texts]
    unusable = bad_pattern(pattern)
    if unusable:
        return kept, [], unusable
    labels = [label for label, text in texts if text is not None]
    names = matched_names(pattern, "\n".join(text for text in kept if text is not None))
    if not names:
        return kept, [], None
    pairs = [(name, placeholder_for(i)) for i, name in enumerate(names)]
    if replace:
        return [None if text is None else replace_names(pattern, dict(pairs), text) for text in kept], pairs, None
    subject = "the " + (f"{', '.join(labels[:-1])} or {labels[-1]}" if len(labels) > 1 else labels[0])
    offer = ", or pass --placeholder-names to file with each name replaced" if flag_offered else ""
    line = f"refusing: {subject} names {', '.join(names)}, which the deny pattern refuses; write placeholders such as host-a and host-b instead{offer}"
    return kept, [], line
