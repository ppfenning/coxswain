"""The edge that reads one account's meter and judges it against that account's own stop."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from agent_tools import pacing, run_store, usage_meter

__all__ = ["published_standings", "standing"]


def standing(runs_dir: Path, key: str, policy: pacing.Policy, now: datetime) -> pacing.AccountVerdict:
    """The verdict on `key`'s weekly percent, from the newest meter row that account published to the store.
    No row, or one that does not parse, is not stopped and says the account is unmeasured."""
    stop = pacing.stop_for(policy, key)
    doc = run_store.newest_meter_per_account(Path(runs_dir)).get(key)
    meter = usage_meter.parse(doc) if doc else None
    if meter is None:
        return pacing.AccountVerdict(False, None, stop, f"{key}: no meter reading; unmeasured, not stopped")
    figure = pacing.AccountFigure(key, "weekly_percent", meter.seven_day.used_percentage, meter.observed_at)
    return pacing.judge_account(figure, stop, now)


def published_standings(runs_dir: Path, policy: pacing.Policy, now: datetime) -> dict[str, pacing.AccountVerdict]:
    """Each account that has published a meter row to the store, with its standing; what `cox chair status` and
    `cox worker status` show."""
    return {key: standing(runs_dir, key, policy, now) for key in run_store.newest_meter_per_account(Path(runs_dir))}
