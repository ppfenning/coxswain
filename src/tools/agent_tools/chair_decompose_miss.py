"""Pure decompose-miss backoff: an intake whose idea file is missing backs off, then escalates. No file, process or clock access."""

from dataclasses import dataclass
from datetime import datetime, timedelta

MISS_ESCALATE_AT = 3
MISS_BACKOFF_BASE_TICKS = 4
MISS_BACKOFF_CAP_SECONDS = 7200


@dataclass(frozen=True)
class DecomposeMiss:
    intake_id: str
    idea_path: str  # the path the launch tried
    count: int  # consecutive misses
    last_miss_at: str  # ISO UTC
    fingerprint: str  # changes when the intake's content, status or idea path changes
    sync_failed: bool = False  # the launch failed at repo sync; `idea_path` then holds the sync-failure line, which names the repo


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def next_miss(
    prev: DecomposeMiss | None,
    intake_id: str,
    idea_path: str,
    fingerprint: str,
    now_iso: str,
    sync_failed: bool = False,
) -> DecomposeMiss:
    count = prev.count + 1 if prev is not None and prev.fingerprint == fingerprint else 1
    return DecomposeMiss(
        intake_id=intake_id,
        idea_path=idea_path,
        count=count,
        last_miss_at=now_iso,
        fingerprint=fingerprint,
        sync_failed=sync_failed,
    )


def backoff_seconds(count: int, tick_seconds: int) -> int:
    ticks = MISS_BACKOFF_BASE_TICKS * 2 ** (max(count, 1) - 1)
    return min(ticks * tick_seconds, MISS_BACKOFF_CAP_SECONDS)


def is_skipped(miss: DecomposeMiss, current_fingerprint: str, now_iso: str, tick_seconds: int) -> bool:
    if current_fingerprint != miss.fingerprint:
        return False
    wait = backoff_seconds(miss.count, tick_seconds)
    if miss.count >= MISS_ESCALATE_AT:
        if not miss.sync_failed:
            return True
        # A sync failure reads the same whether the repo is gone or the host blipped, so it retries after the cap.
        wait = MISS_BACKOFF_CAP_SECONDS
    until = _parse(miss.last_miss_at) + timedelta(seconds=wait)
    return _parse(now_iso) < until


def needs_escalation(miss: DecomposeMiss, reported: bool) -> bool:
    return miss.count >= MISS_ESCALATE_AT and not reported


def escalation_reason(miss: DecomposeMiss) -> str:
    if miss.sync_failed:
        return (
            f"Intake {miss.intake_id} could not sync its repo ({miss.idea_path}) "
            f"{miss.count} times in a row; decompose retries it after a backoff, and a fix to the host or repo "
            f"is what makes it land."
        )
    return (
        f"Intake {miss.intake_id} missed its idea file {miss.idea_path} "
        f"{miss.count} times in a row; decompose is skipped until the intake changes."
    )
