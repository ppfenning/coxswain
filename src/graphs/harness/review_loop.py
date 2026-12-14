"""The phase review loop's rules, pure (L6): what a phase lane does next once its tasks have rolled up, and the one
revision task a `revise` round asks for.

The lane runs, in order: the phase smoke at the tip (L2's `_smoke`), the review (`phase-review`), and on `revise` the
revision task, built and rolled up like any task, then the smoke again at the new tip and the next round, until a round
approves or quarantines the phase. `next` reads where that stands from three facts and gives the one next step:

- the phase's review rounds from the store (`review_rounds`), oldest first. Only the current **episode** counts: when
  the chair reopens a finished phase (work came back to it) it writes a `reopened` row (`REOPENED`), and every round
  up to it belongs to an episode that is over. So a reopened phase never finishes on the `approve` of the last one;
- what git shows (`Progress.revisions`: the rounds whose revision commit is on the phase branch) and what the lane has
  seen run (`Progress.smoked`: the rounds whose smoke passed, or failed in a way the review can judge, at the
  branch's current tip);
- the revision budget: at most `cap` review rounds an episode, and, when the phase has a budget (`budget` > 0), the
  money the episode's rounds and revisions have spent (`spent`).

Round numbers keep counting across episodes (the store keys a round by its number), so an episode's first round is
the one after the last row, whatever it was.

A revise whose revision the budget cannot buy is not a revision: the lane records that round as a quarantine with
`BUDGET_SPENT` as its reason (`recorded`), so the store holds the verdict that finished the phase and the worker
reads it as every other round's. A review that approves a phase whose smoke at that tip failed is recorded as a
quarantine with `APPROVED_FAILING` as its reason, never as the approve. A revise the budget stops buying only after
it was written (the revision's own cost spent the rest, or the budget or cap was lowered) gets a quarantine round of
its own (`unwritten`), for the same reason.

The exception is a revise whose findings are all fat or style: only the review's `kind` on each finding tells them
from a correctness or goal finding. Such a revise the budget cannot buy is recorded as an approval, its reason listing
the fat left, so a phase that meets its goal is not quarantined over a deletion; never while the smoke at that tip
failed, since a phase is never approved with a failing smoke.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from graphs.delivery.review_fat import deferred_fat, deferred_fat_text

__all__ = [
    "APPROVED_FAILING",
    "BUDGET_SPENT",
    "CAP",
    "FAT_LEFT",
    "QUARANTINE_TASK",
    "REOPENED",
    "REVIEW_CAUSE",
    "Progress",
    "Round",
    "Step",
    "episode",
    "next",
    "recorded",
    "revision_id",
    "revision_task",
    "rounds_of",
    "unwritten",
]

CAP = 3  # review rounds an episode may hold
REOPENED = "reopened"  # the chair's row that closes an episode when it reopens the phase
BUDGET_SPENT = "revision budget spent"
APPROVED_FAILING = "the review approved a phase whose smoke had failed"
FAT_LEFT = f"{BUDGET_SPENT}, only fat left: "  # the reason an approve at the cap starts with; the initiative review reads it
# The chair's reaction to a quarantined phase: one `queue_phases` change per task (`store_api.phase_changes_on`), whose
# quarantine carries the cause triage reads, the review's.
QUARANTINE_TASK = "quarantine_task"
REVIEW_CAUSE = "review"
_FINISHED = {"approve": "approved", "quarantine": "quarantined"}

Action = Literal["smoke", "review", "build_revision", "finish"]


@dataclass(frozen=True)
class Round:
    """One `review_rounds` row: its number, verdict (`approve`, `revise`, `quarantine`, or `REOPENED`), why, the
    revision task a revise asked for (`revision_task`, empty otherwise), and what the round cost."""

    number: int
    verdict: str
    reason: str = ""
    revision: Mapping[str, object] = field(default_factory=dict[str, object])
    cost_usd: float = 0.0


@dataclass(frozen=True)
class Progress:
    """What the lane knows besides the rounds: the rounds whose revision commit git shows on the phase branch, and the
    rounds whose smoke has run at the branch's current tip, passed or failed in a way the review judges."""

    revisions: frozenset[int] = frozenset()
    smoked: frozenset[int] = frozenset()

    @classmethod
    def of(cls, revisions: Collection[int], smoked: Collection[int]) -> Progress:
        return cls(frozenset(revisions), frozenset(smoked))


@dataclass(frozen=True)
class Step:
    """The lane's next step. `smoke` and `review` name the round they are for; `build_revision` the round whose
    revision task to build; `finish` the outcome (`approved` or `quarantined`) and, for a quarantine, why."""

    action: Action
    round: int = 0
    outcome: str = ""
    reason: str = ""


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else int(str(value or 0))


def _money(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def rounds_of(rows: Sequence[Mapping[str, object]]) -> tuple[Round, ...]:
    """The store's `review_rounds` rows ({round, verdict, reason, revision_json, cost_usd}) as `Round`s, by number."""
    out = [
        Round(_number(r.get("round")), str(r.get("verdict") or ""), str(r.get("reason") or ""),
              cast("Mapping[str, object]", r.get("revision_json")) if isinstance(r.get("revision_json"), Mapping) else {},
              _money(r.get("cost_usd")))
        for r in rows
    ]
    return tuple(sorted(out, key=lambda r: r.number))


def episode(rounds: Sequence[Round]) -> tuple[Round, ...]:
    """The review rounds of the current episode: every round after the last `REOPENED` row, oldest first."""
    ordered = sorted(rounds, key=lambda r: r.number)
    opened = max((i for i, r in enumerate(ordered) if r.verdict == REOPENED), default=-1)
    return tuple(r for r in ordered[opened + 1:] if r.verdict != REOPENED)


def _afford(held: int, spent: float, cap: int, budget: float) -> bool:
    """Whether one more revision, and the round after it, fit: fewer than `cap` rounds held and money left."""
    return held < cap and not (budget > 0 and spent >= budget)


def next(rounds: Sequence[Round], progress: Progress, cap: int = CAP, spent: float = 0.0, budget: float = 0.0) -> Step:
    """The lane's next step once every task of the phase has rolled up.

    - The episode's last round approved or quarantined: `finish` with that outcome (a quarantine with its reason).
    - It said revise: once git holds its revision, the next round (`smoke` first, until the smoke passed at the new
      tip, then `review`); before, `build_revision`, while the budget still buys one; once it does not, `finish`
      quarantined, `BUDGET_SPENT`.
    - No round yet this episode: round one past the last row (`smoke`, then `review`)."""
    held = episode(rounds)
    last = held[-1] if held else None
    if last is not None and last.verdict in _FINISHED:
        return Step("finish", last.number, _FINISHED[last.verdict], last.reason if last.verdict == "quarantine" else "")
    if last is not None and last.verdict == "revise" and last.number not in progress.revisions:
        if not _afford(len(held), spent, cap, budget):
            return Step("finish", last.number, "quarantined", BUDGET_SPENT)
        return Step("build_revision", last.number)
    upcoming = max((r.number for r in rounds), default=0) + 1
    return Step("review" if upcoming in progress.smoked else "smoke", upcoming)


def unwritten(rounds: Sequence[Round], step: Step) -> Round | None:
    """The round a `finish` step still needs written, or None. A finish on the episode's own approve or quarantine is
    written already. One `next` came to on a revise whose revision the budget no longer buys (the money ran out
    building it, or the budget or cap was lowered since the round was written) has no round saying so: it is written
    as a quarantine of its own, one past the last round, so the worker finishes the phase on it, with its reason
    (`phase_pick.lane_verdict`), rather than reading a revise and building the revision again."""
    held = episode(rounds)
    if step.action != "finish" or (held and held[-1].verdict in _FINISHED):
        return None
    return Round(max((r.number for r in rounds), default=0) + 1, "quarantine", step.reason)


def recorded(rounds: Sequence[Round], number: int, verdict: str, reason: str, progress: Progress, cap: int = CAP,
             spent: float = 0.0, budget: float = 0.0, output: Mapping[str, object] | None = None,
             smoke_failed: bool = False) -> tuple[str, str, list[dict[str, str]] | None]:
    """The (verdict, reason, left) the lane writes for round `number`, whose review (`output`, the `phase-review`
    result) said `verdict`: as it said, except an approve while the smoke at that tip failed (`smoke_failed`), which
    is written as a quarantine, and a revise the budget cannot buy (`next` would finish it). That is written as the
    quarantine it comes to, unless every ask the round would revise is fat or style (`deferred_fat`: the findings that
    say something, and the objections the arbiter upheld) and the smoke did not fail: then the phase is approved and
    the reason lists the fat left, which the next review reads as a previous round's. `left` is that fat, the one
    source of the reason and of the follow-up; None for any other round."""
    if verdict == "approve" and smoke_failed:
        return "quarantine", f"{APPROVED_FAILING}: {reason}" if reason else APPROVED_FAILING, None
    if verdict != "revise":
        return verdict, reason, None
    step = next([*rounds, Round(number, "revise", reason)], progress, cap, spent, budget)
    if step.action != "finish":
        return verdict, reason, None
    left = None if smoke_failed else deferred_fat(_findings(output or {}), _upheld_objections(output or {}))
    if left is not None:
        return "approve", f"{FAT_LEFT}{deferred_fat_text(left)}", left
    return "quarantine", f"{BUDGET_SPENT}: {reason}" if reason else BUDGET_SPENT, None


def revision_id(phase: str, number: int) -> str:
    """The revision task's id: `<phase>-rev-<round>`, as its step rows and roll-up trailers name it."""
    return f"{phase}-rev-{number}"


def revision_of(row: Mapping[str, object]) -> str:
    """Pure. The revision task a `review_rounds` row asked for (`revision_json`'s id, as `store_phases.review_rounds`
    gives it), "" when it names none."""
    revision = row.get("revision_json")
    return str(revision.get("id") or "") if isinstance(revision, Mapping) else ""


def _items(value: object) -> list[Mapping[str, object]]:
    return [cast("Mapping[str, object]", v) for v in cast("list[object]", value) if isinstance(v, Mapping)] \
        if isinstance(value, list) else []


def _part(output: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = output.get(key)
    return cast("Mapping[str, object]", value) if isinstance(value, Mapping) else {}


def _text(value: object) -> str:
    return " ".join(str(value or "").split())


def _findings(output: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The reviewer's findings that say something."""
    return [f for f in _items(_part(output, "review").get("findings")) if _text(f.get("detail"))]


def _upheld_objections(output: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The adversary's objections that stand: none unless it asked for a change, and none when the arbiter sided with
    the reviewer. Both the revision's asks and the cap's fat are read from this list."""
    adversary = _part(output, "adversary")
    sided = _text(_part(output, "arbitration").get("sided_with"))
    if adversary.get("verdict") in (None, "approve") or sided not in ("", "adversary"):
        return []
    return [o for o in _items(adversary.get("objections")) if _text(o.get("why_wrong"))]


def _asks(output: Mapping[str, object]) -> list[str]:
    """What the reviewers asked to change, one line each: the reviewer's findings, then the upheld objections."""
    return [f"{_text(f.get('file')) or '(no file)'}: {_text(f.get('detail'))}"
            + (f" [{_text(f.get('charter_principle'))}]" if _text(f.get("charter_principle")) else "")
            for f in _findings(output)] + [f"{_text(o.get('claim'))}: {_text(o.get('why_wrong'))}"
                                           for o in _upheld_objections(output)]



_TASKS_HEADER = re.compile(r"[#*_`\s]*revision tasks[\s:*_`]*", re.IGNORECASE)
_MARKER = re.compile(r"(?:[-*+]|\d+[.)])\s+(\S.*)")
_SUFFIX = re.compile(r"\.\w+$")
_LOCATION = re.compile(r"(?::\d+|::\w+)$")


def _task_of(item: str) -> tuple[str | None, str]:
    head, sep, edit = item.partition(":")
    path = head.strip().strip("`*\"' ")
    named = bool(sep) and " " not in path and ("/" in path or _SUFFIX.search(path) is not None)
    return (path, edit.strip()) if named else (None, item)


def _fold_lines(lines: Sequence[str]) -> list[str]:
    """Pure. The list items in `lines`, markers stripped. A `-`, `*`, `+`, `1.` or `1)` line opens an item; a plain line
    straight under one continues it; blank lines between items are allowed. The list ends at a heading, or at a plain
    line after a blank. Plain lines before the first item are skipped."""
    items: list[str] = []
    continuing = False
    # bends A2/A3: a single pass over a handful of lines, mutation local to this function
    for line in (raw.strip() for raw in lines):
        marker = _MARKER.fullmatch(line)
        if marker:
            items.append(marker[1])
            continuing = True
        elif not line:
            continuing = False
        elif items and (line.startswith("#") or not continuing):
            break
        elif items:
            items[-1] = f"{items[-1]} {line}"
    return items


def arbiter_tasks(reasoning: str) -> list[tuple[str | None, str]]:
    """Pure. The arbiter's own revision tasks, in order: the list items under the last line that is only a `Revision
    tasks` header (plain, bold or a markdown heading, colon optional) in its raw reasoning. A path is the token before
    the first colon when it has no space and holds a slash or a file suffix, else None and the whole item is the edit.
    Empty when the reasoning has no such header."""
    lines = reasoning.splitlines()
    headers = [i for i, line in enumerate(lines) if _TASKS_HEADER.fullmatch(line.strip())]
    return [_task_of(item) for item in _fold_lines(lines[headers[-1] + 1:])] if headers else []


def _paths_in(text: str) -> list[str]:
    """Pure. The tokens of `text` that are file paths: a slash and a file suffix, once backticks, quotes, brackets,
    trailing punctuation and a trailing `:<line>` or `::<name>` are stripped."""
    tokens = (_LOCATION.sub("", token.strip("`*\"'()[]<>").rstrip(",.;:")) for token in text.split())
    return [token for token in tokens if "/" in token and _SUFFIX.search(token) is not None]


def _surfaces_of(tasks: Sequence[tuple[str | None, str]]) -> list[str]:
    """The distinct file paths the tasks name, in first-seen order: each task's validated path (which may be a root
    file with no slash), then the paths named anywhere in its text."""
    return list(dict.fromkeys(p for path, edit in tasks for p in ([path] if path else []) + _paths_in(f"{path or ''} {edit}")))


def _arbiter_tasks_of(output: Mapping[str, object]) -> list[tuple[str | None, str]]:
    """The tasks in the arbitration's raw `reasoning`. The round's `reason` is never read: `phase_review` flattens it to
    one line on every path, which has lost the newlines the `Revision tasks:` section is read by."""
    return arbiter_tasks(str(_part(output, "arbitration").get("reasoning") or ""))


def revision_task(number: int, reviewer_output: Mapping[str, object]) -> dict[str, object]:
    """The one revision task review round `number` asks for, from the `phase-review` graph's result (its `phase`,
    `goal`, `reason`, and the reviewers' answers): a work item the lane builds like any task of the phase, whose
    roll-up is the round's revision commit (`Cox-Kind: revision`, `Cox-Round`). Its body carries what the reviewers
    asked for, line by line, and the phase's goal, so the builder fixes the phase, not one task. When the arbiter's
    reasoning carries a `Revision tasks:` section, those tasks are the asks alone and every file path they name,
    anywhere in an item's text, is a surface, in first-seen order. Otherwise it declares no surfaces: the files the
    reviewers named are where they looked, not a fence, and a revision across the phase that touched another file was
    stopped at its first build checkpoint ("outside the task's surfaces") with its checks passing. The next review round judges whether it went beyond what was asked."""
    phase = str(reviewer_output.get("phase") or "")
    goal = _text(reviewer_output.get("goal"))
    tasks = _arbiter_tasks_of(reviewer_output)
    asks = [f"{path}: {edit}" if path else edit for path, edit in tasks] \
        or _asks(reviewer_output) or [_text(reviewer_output.get("reason")) or "see the review"]
    body = "\n".join([
        f"Review round {number} of phase {phase} asked for one revision of the phase branch.",
        *([f"\nThe phase's goal: {goal}"] if goal else []),
        "\nChange exactly this, and nothing the reviewers did not ask for:",
        *(f"- {line}" for line in asks),
    ])
    return {
        "id": revision_id(phase, number), "title": f"Revise {phase} after review round {number}", "phase": phase,
        "state": "ready", "kind": "revision", "round": number, "needs": [],
        "surfaces": _surfaces_of(tasks),
        "body": body, "ordered": asks,
    }


def ordered_of(revision: Mapping[str, object]) -> list[str]:
    """The ordered edits a stored round's revision task carries as `ordered`, the asks its body was written from;
    empty when it has none (a row stored before the key existed)."""
    ordered = revision.get("ordered")
    return [str(ask) for ask in cast("list[object]", ordered)] if isinstance(ordered, list) else []
