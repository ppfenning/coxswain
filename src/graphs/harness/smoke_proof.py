"""The smoke files a goal or a review names, and the one pytest line that runs them."""

from __future__ import annotations

import re
from collections.abc import Sequence

_SMOKE_FILE = re.compile(r"(?<![\w/.-])smoke/test_[\w-]+\.py\b")
_SMOKE_PREFIX = "python -m pytest "


def smoke_files(*texts: str) -> list[str]:
    """Every `smoke/test_<name>.py` path in `texts`, first-seen order, each once."""
    return list(dict.fromkeys(path for text in texts for path in _SMOKE_FILE.findall(text)))


def smoke_command(files: Sequence[str]) -> str | None:
    """One pytest line over `files`, or None when there are none."""
    return _SMOKE_PREFIX + " ".join(files) if files else None
