"""Pure. The names rule of `.github/check_clean.py`, applied to the title and body of a filing.

Each line is searched with the deny regex and the matched text is the name, as `names_rule` there does. The
`clean: allow` line marker is not honoured: it belongs to repo files, not to tickets. An empty pattern turns the rule off.
"""

from __future__ import annotations

import re


def _letters(n: int) -> str:
    """Bijective base 26 of `n >= 1`: 1 is a, 26 is z, 27 is aa."""
    return "" if n == 0 else _letters((n - 1) // 26) + chr(ord("a") + (n - 1) % 26)


def placeholder_for(index: int) -> str:
    """The placeholder for the name at zero-based `index` in the sorted names: host-a, host-b, ..., host-z, host-aa."""
    return f"host-{_letters(index + 1)}"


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


def replace_names(pattern: str, title: str, body: str) -> tuple[str, str, list[tuple[str, str]]]:
    """The title and body with each distinct matched name replaced, and the (name, placeholder) pairs in order.

    The names found across both texts, sorted, take host-a, host-b and so on, so the same set of names always gets the
    same mapping. A bad pattern raises `re.error`: check `bad_pattern` first."""
    names = matched_names(pattern, f"{title}\n{body}")
    mapping = {name: placeholder_for(i) for i, name in enumerate(names)}
    if not mapping:
        return title, body, []
    deny = re.compile(pattern)

    def swap(text: str) -> str:
        return "".join(deny.sub(lambda hit: mapping.get(hit.group(0), hit.group(0)), line) for line in text.splitlines(keepends=True))

    return swap(title), swap(body), list(mapping.items())


def gate(
    pattern: str, title: str, body: str, replace: bool, flag_offered: bool = True, subject: str = "the title or body",
) -> tuple[str, str, list[tuple[str, str]], str | None]:
    """The title and body to file, the (name, placeholder) pairs replaced, and the one refusal line or None.

    A bad pattern refuses whatever `replace` says. Without `replace` the refusal names the words and, when
    `flag_offered`, the flag that would replace them. `subject` is what the line says holds the names."""
    unusable = bad_pattern(pattern)
    if unusable:
        return title, body, [], unusable
    names = matched_names(pattern, f"{title}\n{body}")
    if not names:
        return title, body, [], None
    if replace:
        return (*replace_names(pattern, title, body), None)
    offer = ", or pass --placeholder-names to file with each name replaced" if flag_offered else ""
    line = f"refusing: {subject} names {', '.join(names)}, which the deny pattern refuses; write placeholders such as host-a and host-b instead{offer}"
    return title, body, [], line
