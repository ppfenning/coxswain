"""What earlier review rounds ordered, kept so a later round does not undo it.

Pure: plain data in, plain data out. A phase or initiative review round used to judge the diff afresh. The
ordered edits are the asks `review_loop._asks` wrote into the round's revision task, stored beside its body as
`ordered`; `phase_lane.review_args` hands them to the next round, and `prior_rulings_block` renders them as a
prompt section.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

OVERRULE_RULE = (
    "An edit or a removal an earlier ruling ordered is not reversed, and is not fat, scope creep or unneeded, "
    "unless this round explicitly overrules it, naming the ruling and why."
)
_OPERATOR_RULING = re.compile(r"^operator\b.*\bruling\b", re.IGNORECASE)


class Ruling(NamedTuple):
    attempt: int
    edits: tuple[str, ...]


def prior_rulings_block(rulings: Sequence[Ruling], operator_lines: Sequence[str] = ()) -> str:
    """One line per earlier round that ordered edits, then each operator ruling line as written, then the rule that
    keeps them standing once; empty for none."""
    held = [r for r in rulings if r.edits]
    operator = [line.strip() for line in operator_lines if line.strip()]
    if not held and not operator:
        return ""
    lines = [f"round {r.attempt} ordered: {'; '.join(r.edits)}" for r in held]
    return "\n".join([*lines, *operator, OVERRULE_RULE])


def operator_rulings(text: str) -> tuple[str, ...]:
    """The lines of a task's notes that begin "Operator ... ruling", stripped, in order."""
    lines = (line.strip() for line in text.splitlines())
    return tuple(line for line in lines if _OPERATOR_RULING.match(line))
