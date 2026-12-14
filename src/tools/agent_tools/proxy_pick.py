"""Which of a provider's accounts a proxied request goes out with, from what the meter says each has spent.

Pure: the clock, the spend and the policy come in. An account that carries a ceiling, a window start and a window length
is paced by `pacing.assess`; one that does not is unmeasured and never stops a request.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from agent_tools import pacing
from agent_tools.proxy_accounts import Account

__all__ = ["pick_account", "since_text", "window_bounds"]

_STOP = "stop"


def window_bounds(account: Account, now: datetime) -> tuple[datetime, datetime] | None:
    """The repeating window of `account` that holds `now`; None when the account is not paced."""
    if account.ceiling_usd is None or account.window_start is None or account.window_hours is None:
        return None
    length = timedelta(hours=account.window_hours)
    laps = max(0, math.floor((now - account.window_start) / length))
    start = account.window_start + laps * length
    return start, start + length


def since_text(start: datetime) -> str:
    """`start` as the `...Z` UTC second `proxy_usage.used_at` is compared by."""
    return start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _assess(account: Account, spent_usd: float, policy: pacing.Policy, now: datetime) -> pacing.Assessment:
    bounds = window_bounds(account, now)
    start, end = bounds if bounds else (now, now)
    window = pacing.Window(
        start=start, end=end, spent_usd=spent_usd, ceiling_usd=account.ceiling_usd if bounds else None,
        burn_usd_per_hour=0.0, runs_in_flight=0,
    )
    return pacing.assess(window, policy, now)


def _headroom(assessment: pacing.Assessment) -> float:
    """An unmeasured account has no headroom figure and ranks after every measured one."""
    return float("-inf") if assessment.headroom_usd is None else assessment.headroom_usd


def _closed(account: Account, spent_usd: float | None, now: datetime) -> str | None:
    """Why `account` takes no request whatever its spend: a pacing field the file set was unreadable, or the meter
    could not say what a paced account has spent. An unpaced account has nothing to read and is never closed."""
    if account.pacing_problem:
        return account.pacing_problem
    if spent_usd is None and window_bounds(account, now) is not None:
        return "usage not readable; refused until the store answers"
    return None


def pick_account(
    accounts: Sequence[Account], spend_by_id: Mapping[str, float | None], policy: pacing.Policy, now: datetime,
) -> tuple[Account | None, str]:
    """The account with the most headroom whose verdict is not stop, and "". With none, None and the 429 message.

    A spend of None is a meter that could not answer: that account is refused, not counted as unspent. A tie keeps
    the earlier account, so an unpaced file picks its first account as it always did.

    Limitation: the meter is written after a response ends, so concurrent or long streaming requests read the same
    stale spend. `_assess` passes no burn rate and no runs in flight, so headroom is the ceiling less what was spent
    and only the hard stop is enforced, not the pacing module's projection.
    """
    judged: list[tuple[Account, pacing.Assessment | str]] = []
    for a in accounts:
        spent = spend_by_id.get(a.id, 0.0)
        closed = _closed(a, spent, now)
        judged.append((a, closed if closed else _assess(a, spent or 0.0, policy, now)))
    open_ = [(a, v) for a, v in judged if not isinstance(v, str) and v.verdict != _STOP]
    if open_:
        return max(open_, key=lambda pair: _headroom(pair[1]))[0], ""
    stopped = "; ".join(f"{a.id} ({v if isinstance(v, str) else v.reason})" for a, v in judged)
    return None, f"usage limit reached for account {stopped}" if stopped else "no account to choose from"
