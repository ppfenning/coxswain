"""Pure. A names rule over the texts of a filing, modelled on `names_rule` of `.github/check_clean.py`.

Each line is searched with the deny regex and the matched text is the name. This reports every match on a line, where
`check_clean.py` reports the first: a replacement needs them all, so the words listed here are a superset of the ones it
flags. The `clean: allow` line marker is not honoured: it belongs to repo files, not to tickets. An empty pattern turns
the rule off, and `skipped_notice` says so, as `check_clean.py` does. A replacement depends on the name alone, so the
same host takes the same placeholder in every filing and edit.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence


def placeholder_for_name(name: str, width: int = 3) -> str:
    """host- and `width` letters taken from a sha256 of the lower-cased `name`: the same name gives the same placeholder."""
    digest = hashlib.sha256(name.lower().encode("utf-8")).digest()
    return "host-" + "".join(chr(ord("a") + byte % 26) for byte in digest[:width])


def _settle(names: Sequence[str], widths: Mapping[str, int]) -> dict[str, str]:
    marks = {name: placeholder_for_name(name, widths[name]) for name in names}
    clashing = {name for name in names if list(marks.values()).count(marks[name]) > 1}
    return marks if not clashing else _settle(names, {name: widths[name] + (name in clashing) for name in names})


def placeholders(names: Sequence[str]) -> dict[str, str]:
    """One placeholder per name. Names whose placeholders collide are lengthened by one letter, and only those names."""
    return _settle(names, dict.fromkeys(names, 3))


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
    pattern: str, texts: Mapping[str, str], replace: bool, flag_offered: bool = True,
) -> tuple[dict[str, str], list[tuple[str, str]], str | None]:
    """The texts to file under the same labels, the (name, placeholder) pairs replaced, and the one refusal line or None.

    `texts` maps a label to a text that was given; a text not given is left out and stays out. Each name found takes its
    placeholder from `placeholders`, which depends on the name alone: one name takes one placeholder in every text,
    filing and edit. A bad pattern refuses whatever `replace` says. Without `replace` the refusal names the words and,
    when `flag_offered`, the flag that would replace them."""
    unusable = bad_pattern(pattern)
    if unusable:
        return dict(texts), [], unusable
    names = matched_names(pattern, "\n".join(texts.values()))
    if not names:
        return dict(texts), [], None
    marks = placeholders(names)
    pairs = [(name, marks[name]) for name in names]
    if replace:
        return {label: replace_names(pattern, marks, text) for label, text in texts.items()}, pairs, None
    labels = list(texts)
    subject = "the " + (f"{', '.join(labels[:-1])} or {labels[-1]}" if len(labels) > 1 else labels[0])
    offer = ", or pass --placeholder-names to file with each name replaced" if flag_offered else ""
    line = f"refusing: {subject} names {', '.join(names)}, which the deny pattern refuses; write placeholders such as host-a and host-b instead{offer}"
    return dict(texts), [], line
