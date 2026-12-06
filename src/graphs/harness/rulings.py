"""The rulings a revision phase's review must not undo, as prompt text. Pure: plain data in, a string out.

An initiative review round orders edits and a person may rule on a task. The revision phase that carries them out is
reviewed by the phase validator, which has no memory of either. Without them it reads the removal a ruling ordered as
a gap and asks for it back.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

REVISION_PREFIXES = ("revise-", "fix-")
EDIT_KEYS = ("ordered", "added", "removed")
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


def _strings(value: object) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def ordered_edits(rounds: Sequence[Mapping[str, object]]) -> list[str]:
    """One line per edit the rounds' revisions ordered, added or removed, in round order: `round 2 removed: <edit>`."""
    return [
        f"round {r.get('round')} {key}: {edit}"
        for r in rounds
        for revision in [r.get("revision")]
        if isinstance(revision, Mapping)
        for key in EDIT_KEYS
        for edit in _strings(revision.get(key))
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
