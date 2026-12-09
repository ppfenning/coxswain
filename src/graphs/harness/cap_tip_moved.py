"""Whether a phase quarantined at its revision cap has had its branch move since, pure.

A phase the review loop quarantined with `review_loop.BUDGET_SPENT` sits there until someone acts, even when a commit
that answers the quarantining round was pushed to the phase branch after it (2026-12-07/08: two phases waited a day
for a hand approval). The chair asks `tip_moved` of each such quarantine (`chair_phase_queue.final_reviews`): when it
says the branch moved, the phase gets one final review on the new tip (`review_loop.FINAL_REVIEW`), not a new
revision budget.

The facts come from two edges and nothing here reads a clock, a repository or the environment:
- the phase's `review_rounds` rows (`store_phases.review_rounds`), from which `cap_quarantine` takes the quarantine:
  its round, when it was decided, the tip it reviewed (`head_sha`, blank on a row written before the lane kept it),
  and whether this episode already holds the final review;
- the commits on the phase branch since that point (`LOG_ARGS`, parsed by `parse_log`), each a sha, a commit time and
  its trailers.

A commit counts only when it carries this phase's trailers (`Cox-Initiative` and `Cox-Phase`): a merge of the parent
or a commit of another phase is not an answer to the review. With a tip recorded, every listed commit but that tip
counts (the edge lists `<tip>..<branch>`); with none, only commits dated after the quarantine was decided count.
A quarantine whose final review was already granted never qualifies, so the extra round runs once.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from harness import review_loop

__all__ = ["LOG_ARGS", "CapQuarantine", "Commit", "cap_quarantine", "log_args", "parse_log", "tip_moved"]

_FIELD, _RECORD = "\x1f", "\x1e"
LOG_ARGS = ("log", f"--format=%H{_FIELD}%cI{_FIELD}%(trailers:only,unfold){_RECORD}")  # what `parse_log` reads
INITIATIVE_TRAILER, PHASE_TRAILER = "Cox-Initiative", "Cox-Phase"


@dataclass(frozen=True)
class CapQuarantine:
    """The facts of one cap quarantine: the quarantining round, when it was decided (an ISO time, "" when unknown),
    the branch tip it reviewed (None when the row kept none), and whether the final review was already granted."""

    round: int
    quarantined_at: str
    head_sha: str | None
    extra_used: bool


@dataclass(frozen=True)
class Commit:
    """One commit on the phase branch: its sha, its commit time (ISO) and its trailers, key to the values given."""

    sha: str
    at: str
    trailers: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])


def _instant(text: str) -> datetime | None:
    try:
        at = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _ours(commit: Commit, initiative: str, phase: str) -> bool:
    return (initiative in commit.trailers.get(INITIATIVE_TRAILER, ())
            and phase in commit.trailers.get(PHASE_TRAILER, ()))


def tip_moved(quarantine: CapQuarantine, commits: Sequence[Commit], initiative: str, phase: str) -> bool:
    """Whether the phase branch gained a commit of this phase since `quarantine`: never once the final review was
    granted; with a recorded tip, any listed commit of the phase but that tip; with none, one dated after the
    quarantine (none when its time is unknown or unreadable, so an undated quarantine never qualifies on a guess)."""
    if quarantine.extra_used:
        return False
    ours = [c for c in commits if _ours(c, initiative, phase)]
    if quarantine.head_sha:
        return any(c.sha != quarantine.head_sha for c in ours)
    since = _instant(quarantine.quarantined_at)
    if since is None:
        return False
    return any((at := _instant(c.at)) is not None and at > since for c in ours)


def cap_quarantine(rows: Sequence[Mapping[str, object]]) -> CapQuarantine | None:
    """The cap quarantine the phase's `review_rounds` rows end on, or None: the current episode's last quarantine
    round, when its reason starts with `review_loop.BUDGET_SPENT` and nothing but the final review's row follows it.
    `extra_used` is that row's presence; `head_sha` and `quarantined_at` are the quarantine row's own."""
    held = review_loop.episode(review_loop.rounds_of(rows))
    if review_loop.final(held):
        quarantines = [r for r in held if r.verdict == "quarantine"]
        last = quarantines[-1] if quarantines else None
    else:
        last = held[-1] if held else None
    if last is None or last.verdict != "quarantine" or not last.reason.startswith(review_loop.BUDGET_SPENT):
        return None
    row = next((r for r in rows if str(r.get("round")) == str(last.number)), {})
    head = str(row.get("head_sha") or "")
    return CapQuarantine(last.number, str(row.get("decided_at") or ""), head or None, review_loop.final(held))


def log_args(quarantine: CapQuarantine, branch: str) -> list[str]:
    """The `git` arguments (after `-C <repo>`) that list the commits `tip_moved` reads: those after the recorded tip,
    or, with none, those committed since the quarantine (`tip_moved` checks the time again)."""
    if quarantine.head_sha:
        return [*LOG_ARGS, f"{quarantine.head_sha}..{branch}"]
    return [*LOG_ARGS, *([f"--since={quarantine.quarantined_at}"] if quarantine.quarantined_at else []), branch]


def parse_log(text: str) -> list[Commit]:
    """The commits `LOG_ARGS` printed, newest first as git lists them; a record without a sha is skipped."""
    out: list[Commit] = []
    for record in text.split(_RECORD):
        parts = record.strip("\n").split(_FIELD)
        if len(parts) != 3 or not parts[0].strip():
            continue
        trailers: dict[str, tuple[str, ...]] = {}
        for line in parts[2].splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip():
                trailers[key.strip()] = (*trailers.get(key.strip(), ()), value.strip())
        out.append(Commit(parts[0].strip(), parts[1].strip(), trailers))
    return out
