"""The rulings a revision phase's review must not undo, as prompt text. Pure: plain data in, a string out.

An initiative review round orders edits and a person may rule on a task. The revision phase that carries them out is
reviewed by the phase validator, which has no memory of either. Without them it reads the removal a ruling ordered as
a gap and asks for it back.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from harness.review_loop import ordered_of

REVISION_PREFIXES = ("revise-", "fix-")
RULE = (
    "an edit an earlier ruling ordered, or a removal it ordered, is not reversed unless this round explicitly "
    "overrules it, naming the ruling and why"
)


def is_revision_phase(phase_id: str) -> bool:
    return phase_id.startswith(REVISION_PREFIXES)


def operator_rulings(notes: str, operator_ruling: str | None = None) -> list[str]:
    """Each note line that begins 'Operator' and contains 'ruling', then the `operator_ruling` field when it has text."""
    lines = (line.strip() for line in notes.splitlines())
    found = [line for line in lines if line.startswith("Operator") and "ruling" in line]
    field = (operator_ruling or "").strip()
    return [*found, *([field] if field else [])]


def ordered_edits(rounds: Sequence[Mapping[str, object]]) -> list[str]:
    """One line per edit the rounds' revisions ordered, in round order: `round 2 ordered: <edit>`. A removal a round
    ordered is part of the ordered text; `review_loop.revision_task` stores no other key."""
    return [
        f"round {r.get('round')} ordered: {edit}"
        for r in rounds
        for revision in [r.get("revision")]
        if isinstance(revision, Mapping)
        for edit in ordered_of(revision)
    ]


def ruling_block(edits: Sequence[str], rulings: Sequence[str]) -> str:
    """The edits and rulings, one per line, then the rule. Empty when there is neither, so a prompt is left as it was."""
    if not edits and not rulings:
        return ""
    return "\n".join(["RULINGS ALREADY MADE, which this review must keep:", *edits, *rulings, "", f"The rule: {RULE}."])


def phase_rulings(phase_id: str, rounds: Sequence[Mapping[str, object]], tasks: Iterable[Mapping[str, object]]) -> str:
    """The block for a phase: empty unless it is a revision phase. A task's note text is its `body`."""
    if not is_revision_phase(phase_id):
        return ""
    rulings = [
        ruling
        for task in tasks
        for ruling in operator_rulings(str(task.get("body") or ""), str(task.get("operator_ruling") or ""))
    ]
    return ruling_block(ordered_edits(rounds), list(dict.fromkeys(rulings)))


def review_rulings(
    phase_id: str, whole_initiative: bool, rounds: Sequence[Mapping[str, object]], tasks: Iterable[Mapping[str, object]]
) -> str:
    """The block for one review. A revision phase gets the initiative's ordered edits and the tasks' operator rulings.
    The initiative review gets the operator rulings only, its own earlier rounds being in `previous`."""
    if not whole_initiative:
        return phase_rulings(phase_id, rounds, tasks)
    found = [
        ruling
        for task in tasks
        for ruling in operator_rulings(str(task.get("body") or ""), str(task.get("operator_ruling") or ""))
    ]
    return ruling_block([], list(dict.fromkeys(found)))
