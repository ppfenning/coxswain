"""Git merge driver for smoke/timings.json: a per-key union of two sides.

Run as a plain file path, `merge_timings.py BASE OURS THEIRS`, with only the
standard library, so a scratch worktree needs nothing but the interpreter.
"""

import json
import sys
from pathlib import Path

_ABSENT = object()


def merge_timings(base: dict, ours: dict, theirs: dict) -> dict:
    """Merge per key; where both sides changed one key differently, theirs wins.

    In `git merge X`, theirs is X, the branch being merged in: the phase branch in `merge_into`, the initiative
    branch in `conflict_commit`."""
    def pick(key: str):
        b, o, t = base.get(key, _ABSENT), ours.get(key, _ABSENT), theirs.get(key, _ABSENT)
        if o == t:
            return o
        if o == b:
            return t
        if t == b:
            return o
        return o if t is _ABSENT else t

    picked = {key: pick(key) for key in sorted({*base, *ours, *theirs})}
    return {key: value for key, value in picked.items() if value is not _ABSENT}


def indent_of(text: str) -> int:
    """Width of the first indented line, or two when no line is indented."""
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        if stripped and len(line) > len(stripped):
            return len(line) - len(stripped)
    return 2


def render(merged: dict, ours_text: str) -> str:
    """JSON text indented like ours, ending in a newline exactly when ours does."""
    body = json.dumps(merged, indent=indent_of(ours_text))
    return body + "\n" if ours_text.endswith("\n") else body


def parse_timings(text: str) -> dict | None:
    """The object of string keys to numbers in text, or None when it is anything else."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    numbers = all(type(v) in (int, float) for v in data.values())
    return data if numbers else None


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return 1
    base_path, ours_path, theirs_path = (Path(a) for a in argv)
    try:
        ours_text = ours_path.read_text()
        base, ours, theirs = (
            parse_timings(text)
            for text in (base_path.read_text(), ours_text, theirs_path.read_text())
        )
    except OSError:
        return 1
    if base is None or ours is None or theirs is None:
        return 1
    ours_path.write_text(render(merge_timings(base, ours, theirs), ours_text))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
