"""What earlier review rounds ordered, kept so a later round does not undo it.

Pure: plain data in, plain data out. A phase or initiative review round used to judge the diff afresh. The
ordered edits are the asks `review_loop._asks` wrote into the round's revision task, stored beside its body as
`ordered`; `phase_lane.review_args` hands them to the next round, and `prior_rulings_block` renders them as a
prompt section.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

OVERRULE_RULE = (
    "An edit or a removal an earlier ruling ordered is not reversed, and is not fat, scope creep or unneeded, "
    "unless this round explicitly overrules it, naming the ruling and why."
)


class Ruling(NamedTuple):
    attempt: int
    edits: tuple[str, ...]


def ruling_lines(rulings: Sequence[Ruling], *, label: str = "") -> list[str]:
    """One line per earlier round that ordered edits: `round 2 ordered: a; b`, `label` in front of each."""
    return [f"{label}round {r.attempt} ordered: {'; '.join(r.edits)}" for r in rulings if r.edits]


def prior_rulings_block(rulings: Sequence[Ruling]) -> str:
    """The round lines, then the rule that keeps them standing; empty for none."""
    lines = ruling_lines(rulings)
    return "\n".join([*lines, OVERRULE_RULE]) if lines else ""
