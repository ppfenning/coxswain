"""What earlier review rounds ordered, kept so a later round does not undo it.

Pure: plain data in, plain data out. Each review round in the fix loop used to
judge the diff afresh, so round 3 could order a test that round 8 ordered
deleted. The loop keeps one `Ruling` per revise round and hands the next round
`prior_rulings_block` as a prompt section.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

OVERRULE_RULE = (
    "An edit an earlier round ordered is not fat, scope creep or unneeded unless this round "
    "explicitly overrules it, naming the round and why."
)


class Ruling(NamedTuple):
    attempt: int
    verdict: str
    edits: tuple[str, ...]


def ordered_edits(
    review: Mapping[str, Any],
    adversary: Mapping[str, Any] | None,
    arbitration: Mapping[str, Any] | str | None,
    verdict: str,
) -> list[str]:
    """The edits a round ordered: one `file: detail` per charter finding, then the arbiter's reasoning.

    An approve orders nothing. The adversary's objections reach the builder through the
    arbitration, so `adversary` is accepted for the round's shape and not read here.
    """
    if verdict != "revise":
        return []
    findings = [
        f"{finding.get('file')}: {finding.get('detail')}" if finding.get("file") else str(finding.get("detail"))
        for finding in review.get("findings") or []
    ]
    reasoning = arbitration.get("reasoning") if isinstance(arbitration, Mapping) else None
    return [*findings, str(reasoning)] if reasoning else findings


def with_ruling(
    rulings: tuple[Ruling, ...],
    attempt: int,
    review: Mapping[str, Any],
    adversary: Mapping[str, Any] | None,
    arbitration: Mapping[str, Any] | str | None,
    verdict: str,
) -> tuple[Ruling, ...]:
    """`rulings` plus this round's, as a new tuple; an approve leaves them as they were."""
    if verdict != "revise":
        return rulings
    return (*rulings, Ruling(attempt, verdict, tuple(ordered_edits(review, adversary, arbitration, verdict))))


def prior_rulings_block(rulings: Sequence[Ruling]) -> str:
    """One line per earlier round, then the rule that keeps its orders standing; empty for none."""
    if not rulings:
        return ""
    lines = [f"round {r.attempt} ({r.verdict}) ordered: {'; '.join(r.edits)}" for r in rulings]
    return "\n".join([*lines, OVERRULE_RULE])
