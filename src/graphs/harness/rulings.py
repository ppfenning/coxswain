"""The rulings a revision phase's review and builds must not undo, as prompt text. Pure: plain data in, a string out.

An initiative review round orders edits and a person may rule on a task. The revision phase that carries them out is
built and reviewed by models with no memory of either. Without them a reviewer reads the removal a ruling ordered as
a gap and asks for it back, and a builder re-adds it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from graphs.delivery.prior_rulings import OVERRULE_RULE, Ruling, ruling_lines
from harness.review_loop import ordered_of

# The ids `initiative_review.revision_phase` and `fix_phase` give; test_rulings.py checks they still match.
REVISION_PREFIXES = ("revise-", "fix-")


def is_revision_phase(phase_id: str) -> bool:
    return phase_id.startswith(REVISION_PREFIXES)


def operator_rulings(notes: str) -> list[str]:
    """Each note line that begins 'Operator' and contains 'ruling'."""
    lines = (line.strip() for line in notes.splitlines())
    return [line for line in lines if line.startswith("Operator") and "ruling" in line]


def ruling_block(rulings: Sequence[Ruling], operator: Sequence[str]) -> str:
    """The initiative rounds' ordered edits and the operator's rulings, then the rule. Empty when there is neither, so
    a prompt is left as it was. The `initiative ` label keeps the lines apart from the phase's own `round 2 ordered:`."""
    lines = [*ruling_lines(rulings, label="initiative "), *operator]
    if not lines:
        return ""
    return "\n".join(["RULINGS ALREADY MADE, which this review must keep:", *lines, "", OVERRULE_RULE])


def task_rulings(tasks: Iterable[Mapping[str, object]]) -> list[str]:
    """The tasks' operator rulings, each once, in order: the note lines of each task's `body`. Only that form is read.
    A work file has no dedicated ruling field; `read_item` drops an `operator_ruling` key. A ruling on any task given
    here reaches every revise phase's review, so the caller passes the initiative's tasks that are not dropped."""
    found = (line for task in tasks for line in operator_rulings(str(task.get("body") or "")))
    return list(dict.fromkeys(found))


def review_rulings(
    phase_id: str, whole_initiative: bool, rounds: Sequence[Mapping[str, object]], tasks: Iterable[Mapping[str, object]]
) -> str:
    """The block for one review. A revision phase gets the initiative's ordered edits and the tasks' operator rulings;
    any other phase gets none. The initiative review gets the operator rulings only, its own earlier rounds being in
    `previous`."""
    if whole_initiative:
        return ruling_block([], task_rulings(tasks))
    if not is_revision_phase(phase_id):
        return ""
    held = [
        Ruling(int(str(r.get("round") or 0)), tuple(ordered_of(revision)))
        for r in rounds
        for revision in [r.get("revision")]
        if isinstance(revision, Mapping)
    ]
    return ruling_block(held, task_rulings(tasks))
