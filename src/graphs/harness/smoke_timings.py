"""Name a new smoke file in smoke/timings.json at a placeholder, so the committed-timings check passes without a model turn.

Pure: plain mappings and strings in, a new mapping or string out. The next smoke run replaces the placeholder with the
file's measured seconds; nothing here measures anything.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from statistics import median

DEFAULT_SECONDS = 5.0


def smoke_files(names: Sequence[str]) -> list[str]:
    """The keys of the smoke test files among `names` (base names): `smoke/<name>` for each `test_*.py`, sorted."""
    return sorted(f"smoke/{name}" for name in names if name.startswith("test_") and name.endswith(".py"))


def placeholder_seconds(timings: Mapping[str, float]) -> float:
    """The median of the recorded seconds, to one decimal as the file keeps them; `DEFAULT_SECONDS` when none."""
    return round(median(timings.values()), 1) if timings else DEFAULT_SECONDS


def with_new_smoke_files(timings: Mapping[str, float], files: Sequence[str], placeholder: float) -> dict[str, float]:
    """`timings` plus every file in `files` it does not name, at `placeholder`. Existing entries are untouched."""
    return {**timings, **{name: placeholder for name in files if name not in timings}}


def timings_text(timings: Mapping[str, float]) -> str:
    """The timings file's layout: sorted keys, one per line (indent 0), a trailing newline."""
    return json.dumps(dict(timings), indent=0, sort_keys=True) + "\n"


def folded_timings(text: str, files: Sequence[str]) -> tuple[str | None, str | None]:
    """(new file text, note) for the timings file `text` and the smoke `files` now in the tree.

    The text is None when nothing changes or the file is malformed; the note is set only for a malformed file.
    """
    try:
        value = json.loads(text)
    except ValueError as error:
        return None, f"smoke/timings.json is malformed; left alone: {error}"
    if not (
        isinstance(value, dict) and all(isinstance(s, int | float) and not isinstance(s, bool) for s in value.values())
    ):
        return None, "smoke/timings.json is malformed; left alone: it must map each smoke file to a number"
    grown = with_new_smoke_files(value, files, placeholder_seconds(value))
    return (None if grown == value else timings_text(grown)), None
