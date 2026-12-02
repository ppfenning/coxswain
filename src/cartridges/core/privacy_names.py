from __future__ import annotations

import re

NAMES_VARIABLE = "COXSWAIN_CLEAN_DENY"


def names_usable(value: str | None) -> bool:
    """The one rule the doctor row and the launch refusal share: the names pattern is non-empty and compiles as a regex."""
    if not value:
        return False
    try:
        re.compile(value)
    except re.error:
        return False
    return True
