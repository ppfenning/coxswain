"""Data behind `cox dash --detail spend`: today's and this week's spend broken down by
initiative, role and model, the costliest tasks, and a projection to the weekly hard stop.

Cost totals come from `run_store.cost_since`, exactly as the loop's own accounting reads
them. The breakdown rows come from flattening `run_store.usages`, each call keeping the
fields the loop already carries (`role`, `model`, `task_id`, `cost_usd`), joined to
`run_store.work_items` for `initiative`. The projection reuses `usage_meter`'s own
percentage-of-quota accounting (`as_window`, `resets_at`) rather than a dollar ceiling,
so it answers the same question the loop's weekly hard stop asks.

`total_usd` (from `cost_since`, straight off `node_calls`) and the breakdown (from
`usages`, which reads a run's `.usage.json` file instead of its `node_calls` rows
whenever one exists) are two cuts of the same spend, not one figure derived from the
other, and they need not agree: a corrected usage file, or a live run `cost_since`
counts that `usages` does not, can move one without the other. Each window therefore
also reports `attributed_usd` (the sum of the rows the breakdown is built from) and
`unattributed_usd` (`total_usd` minus `attributed_usd`, `None` when there is no total),
so a reader of the breakdown can see whether it actually accounts for the headline
figure instead of assuming it.

`_totals_by` sums every row's `cost_usd` at full precision before rounding: rounding a
running total on each addition would drop any row under half a cent (it rounds to
nothing before the next row can add to it), so a category built entirely of cheap calls
could show $0.00. Each total is rounded exactly once, to the cent, only when it is
written into the dict this module returns.

`build` also carries the schema-1 keys `schema`, `kind`, `at`, `five_hour`, `weekly`,
`history` and `daily` that coxtop parses. `schema1_keys` computes them as pure data from
the feed's spend block, its spend series, the ledger rows and the ceilings; `_schema1_edge`
does the reads.

`group_spend`, `project_to_hard_stop` and `schema1_keys` are the pure core: plain data in,
plain data out, no clock and no filesystem. `_rows_since` and `build` are the thin edge.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_tools import dash_contract, dash_feed, route, run_store, usage_meter, usage_window
from agent_tools.dash_spend_series import spend_series

__all__ = ["build", "group_spend", "project_to_hard_stop", "schema1_keys"]

TOP_N_DEFAULT = 5
_WEEKLY_SPAN = timedelta(days=7)
_FIVE_HOURS = timedelta(hours=5)


def _initiative_map(runs_dir: Path) -> dict[str, str | None]:
    """Edge lookup table: `task_id -> initiative` from `work_items`."""
    return {row.get("task_id"): row.get("initiative") for row in run_store.work_items(runs_dir)}


def _calls_of(usage: Any) -> list[dict[str, Any]]:
    """The `calls` list of one `run_store.usages` entry; empty when the shape is not one."""
    calls = usage.get("calls") if isinstance(usage, dict) else None
    return calls if isinstance(calls, list) else []


def _rows_since(runs_dir: Path, since: str) -> list[dict[str, Any]]:
    """Edge. Every call from `run_store.usages(runs_dir)` with `ts >= since`, kept to
    `initiative`, `role`, `model`, `task_id`, `cost_usd`, `ts`. `initiative` is `None`
    when the call's `task_id` has no matching `work_items` row."""
    initiatives = _initiative_map(runs_dir)
    return [
        {
            "initiative": initiatives.get(call.get("task_id")),
            "role": call.get("role"),
            "model": call.get("model"),
            "task_id": call.get("task_id"),
            "cost_usd": float(call.get("cost_usd") or 0.0),
            "ts": call["ts"],
        }
        for usage in run_store.usages(runs_dir).values()
        for call in _calls_of(usage)
        if isinstance(call.get("ts"), str) and call["ts"] >= since
    ]


def _totals_by(rows: list[dict[str, Any]], key: str) -> dict[str, float]:
    """Pure: summed `cost_usd` per distinct value of `key`. Every row's `cost_usd` is
    added to a full-precision running total; each total is rounded to the cent exactly
    once, when it is copied into the returned dict, never on any intermediate addition."""
    raw: dict[str, float] = {}
    for row in rows:
        name = str(row.get(key))
        raw[name] = raw.get(name, 0.0) + float(row.get("cost_usd") or 0.0)
    return {name: round(total, 2) for name, total in raw.items()}


def group_spend(rows: list[dict[str, Any]], top_n: int = TOP_N_DEFAULT) -> dict[str, Any]:
    """Pure. `rows` is a plain list of `{initiative, role, model, task_id, cost_usd}`.
    Returns `attributed_usd` (the summed `cost_usd` of exactly these rows, so a caller
    can check the breakdown against a total from elsewhere rather than assume it),
    totals by initiative, role and model, and the `top_n` costliest tasks (summed per
    `task_id` at full precision, rounded once, cost descending, `task_id` ascending to
    break a tie)."""
    by_task = _totals_by(rows, "task_id")
    top_tasks = sorted(by_task.items(), key=lambda pair: (-pair[1], pair[0]))[:top_n]
    return {
        "attributed_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in rows), 2),
        "by_initiative": _totals_by(rows, "initiative"),
        "by_role": _totals_by(rows, "role"),
        "by_model": _totals_by(rows, "model"),
        "top_tasks": [{"task_id": task_id, "cost_usd": cost_usd} for task_id, cost_usd in top_tasks],
    }


def project_to_hard_stop(
    used_pct: float, ceiling_pct: float, burn_pct_per_hour: float, hours_until_reset: float,
) -> dict[str, Any]:
    """Pure. Remaining quota and the hours left at the current burn rate before it is
    spent, against `hours_until_reset`. A burn rate at or below zero never divides:
    the quota then never runs out on its own, so exhaustion reads as unreachable."""
    remaining_pct = ceiling_pct - used_pct
    hours_to_exhaustion = remaining_pct / burn_pct_per_hour if burn_pct_per_hour > 0 else float("inf")
    return {
        "remaining_pct": remaining_pct,
        "hours_to_exhaustion": hours_to_exhaustion,
        "hits_before_reset": hours_to_exhaustion < hours_until_reset,
    }


def _midnight(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _unattributed(total: float | None, attributed: float) -> float | None:
    """Pure. `total` minus `attributed`, rounded to the cent; `None` when there is no total to compare."""
    return None if total is None else round(total - attributed, 2)


def _spend_window(runs_dir: Path, since: datetime, top_n: int) -> dict[str, Any]:
    """Edge. One window's total (via `cost_since`, as the loop's own accounting reads it)
    next to its grouping and costliest tasks (via the pure `group_spend`, built from
    `usages`). The two are independent reads and need not agree, so `unattributed_usd`
    reports the gap rather than letting the breakdown imply it accounts for the total."""
    since_text = since.isoformat()
    total = run_store.cost_since(runs_dir, since_text)
    grouped = group_spend(_rows_since(runs_dir, since_text), top_n)
    return {
        "total_usd": total,
        "unattributed_usd": _unattributed(total, grouped["attributed_usd"]),
        "since": since_text,
        **grouped,
    }


def _projection(now: datetime) -> dict[str, Any] | None:
    """Edge. The weekly-hard-stop projection from `usage_meter`'s own quota accounting;
    `None` when no rate-limit reading is available to project from."""
    meter = usage_meter.read()
    if not isinstance(meter, usage_meter.Meter):  # none, or a quota reading with no weekly percentage
        return None
    entry = meter.seven_day
    window = usage_meter.as_window(entry, now, _WEEKLY_SPAN)
    hours_until_reset = (entry.resets_at - now) / timedelta(hours=1)
    return {
        "resets_at": entry.resets_at.isoformat(),
        "ceiling_pct": window.ceiling_usd,
        "used_pct": window.spent_usd,
        "burn_pct_per_hour": window.burn_usd_per_hour,
        **project_to_hard_stop(window.spent_usd, window.ceiling_usd, window.burn_usd_per_hour, hours_until_reset),
    }


def _window_v1(fraction: float | None, ceiling_usd: float, resets_at: str | None) -> dict[str, Any]:
    """Pure. One quota window; an unknown fraction reads 0.0 and an unknown reset time "", as the feed does."""
    known = float(fraction or 0.0)
    return {
        "fraction": known,
        "used_usd": known * ceiling_usd,
        "ceiling_usd": ceiling_usd,
        "resets_at": resets_at or "",
    }


def _share(spend_usd: float, ceiling_usd: float) -> float:
    return spend_usd / ceiling_usd if ceiling_usd > 0 else 0.0


def _parse_ts(text: Any) -> datetime | None:
    """Pure. An ISO timestamp as an aware datetime, a naive one read as UTC; `None` when it is not one."""
    try:
        parsed = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _spend_between(dated: list[tuple[datetime, float]], start: datetime, end: datetime) -> float:
    """Pure. Summed cost of the rows with `start <= ts <= end`, at full precision."""
    return sum(cost for ts, cost in dated if start <= ts <= end)


def schema1_keys(
    spend: dict[str, Any],
    series: list[list],
    rows: list[dict[str, Any]],
    window_ceiling_usd: float | None,
    weekly_ceiling_usd: float | None,
    now: str,
    reset: usage_window.WeeklyReset | None = None,
) -> dict[str, Any]:
    """Pure. The schema-1 keys coxtop parses. `spend` is the feed's spend block and `series`
    its `[at, cumulative_usd]` pairs, read only for their timestamps. `rows` carry `ts` and
    `cost_usd`. The week starts at the latest `reset` at or before `now` (a rolling 7 days
    with no reset; unbounded when `now` does not parse). A `history` point's `weekly` is the
    spend from the week's start to the point and its `five_hour` the spend in the five hours
    before it, each over its ceiling, 0.0 when that ceiling is unknown. `daily` sums the
    week's rows per `ts[:10]` day, rounded once, days ascending."""
    five_hour_ceiling = float(window_ceiling_usd or 0.0)
    weekly_ceiling = float(weekly_ceiling_usd or 0.0)
    now_dt = _parse_ts(now)
    week_start = datetime.min.replace(tzinfo=UTC) if now_dt is None else usage_window.weekly_window_start(now_dt, reset)
    in_week = [
        (ts, row) for row in rows if (ts := _parse_ts(row.get("ts"))) is not None and ts >= week_start
    ]
    dated = [(ts, float(row.get("cost_usd") or 0.0)) for ts, row in in_week]
    per_day = _totals_by([{"day": str(row["ts"])[:10], "cost_usd": row.get("cost_usd")} for _, row in in_week], "day")
    points = [(at, _parse_ts(at)) for at, _ in series]
    return {
        "schema": dash_contract.CONTRACT_VERSION,
        "kind": "spend",
        "at": now,
        "five_hour": _window_v1(spend.get("five_hour_fraction"), five_hour_ceiling, spend.get("five_hour_resets_at")),
        "weekly": _window_v1(spend.get("weekly_fraction"), weekly_ceiling, spend.get("weekly_resets_at")),
        "history": [
            {
                "at": at,
                "five_hour": _share(_spend_between(dated, point - _FIVE_HOURS, point), five_hour_ceiling)
                if point is not None else 0.0,
                "weekly": _share(_spend_between(dated, week_start, point), weekly_ceiling)
                if point is not None else 0.0,
            }
            for at, point in points
        ],
        "daily": [{"day": day, "cost": per_day[day]} for day in sorted(per_day)],
    }


def _profile_weekly_reset() -> usage_window.WeeklyReset | None:
    """Edge. The routing profile's `weekly_reset`, parsed as the chair parses it; `None` when
    the profile is missing, unreadable or unparseable, or sets no reset."""
    try:
        profile = route.parse_profile(dash_feed._profile_path().read_text(encoding="utf-8"))
    except (OSError, route.ProfileError):
        return None
    return usage_window.parse_weekly_reset(profile.get("weekly_reset"))


def _schema1_edge(
    runs_dir: Path, now: str, since_week: datetime, reset: usage_window.WeeklyReset | None,
) -> dict[str, Any]:
    """Edge. Reads the feed's own spend block, profile ceilings and spend series, and the
    week's ledger rows, and hands them to `schema1_keys`."""
    rows = _rows_since(runs_dir, since_week.isoformat())
    window_ceiling, weekly_ceiling = dash_feed._profile_ceilings()
    series = spend_series(dash_feed._spend_points({"week": rows}), dash_feed._parse_now(now))
    spend = dash_feed._spend_v1(dash_feed._spend(runs_dir, now))
    return schema1_keys(spend, series, rows, window_ceiling, weekly_ceiling, now, reset)


def build(runs_dir: Path, now: str) -> dict[str, Any]:
    """Edge. The data behind `cox dash --detail spend`: the schema-1 keys, today's and
    this week's spend, each broken down by initiative, role and model with the costliest
    tasks, and a projection to the weekly hard stop."""
    now_dt = datetime.fromisoformat(now)
    reset = _profile_weekly_reset()
    since_week = usage_window.weekly_window_start(now_dt, reset)
    return {
        **_schema1_edge(runs_dir, now, since_week, reset),
        "today": _spend_window(runs_dir, _midnight(now_dt), TOP_N_DEFAULT),
        "week": _spend_window(runs_dir, since_week, TOP_N_DEFAULT),
        "projection": _projection(now_dt),
    }
