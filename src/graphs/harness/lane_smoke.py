"""The phase smoke, pure: what a phase lane's `level` gate run means, and when an earlier run of it stands (plan L2).

Once every task of a phase has rolled up, the lane runs the level gate (`check_gate`'s `level`: the cartridge's
`level_checks` and `.agent-checks`' `# level: phase` section) once, in the phase worktree at the phase tip, and writes
one `smoke` step row (`phase/smoke/<round>`): the smoke before review round `round`. It runs again for each later
round, after that round's revision (L6). A phase whose level gate lists nothing still gets a row (`none`), so the
worker can tell a smoke that passed from a lane that ended before its smoke ran.

A pass is evidence only for the tip it ran on, and only on the host it ran on: what a suite skips depends on the
machine (no docker, a missing tool), so a pass that ran 9 tests and skipped 126 on one host says nothing about
another. A row records the host (`host`, the worker's name) and `reusable` when it passed and no check of it ran
nothing but skips; a later lane of the phase on the same host, at the same tip, with the same commands, then writes a
`reused` row naming that run instead of running the suite again. A lane on another host runs it. Legitimate platform
skips beside real passes do not stop reuse. A failure is never reused.

How a failed smoke ends is the worker's (`phase_pick.lane_verdict`): no review, and the phase is not parked `built`.
A real failure finishes the phase `failed` at once, since a retry would run the same commands on the same tip. A
harness fault (a check that could not run, `checks.is_harness_fault`) goes back to the queue once; a second one at
the same tip finishes it `failed`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from harness.checks import (
    DEFAULT_CHECK_TIMEOUT_S,
    check_timeout,
    failed_on_network,
    is_harness_fault,
    quarantine_reason,
)

__all__ = ["SCALE_VAR", "Smoke", "outcome", "result_json", "reusable", "scale_of", "scale_timeouts", "skips_only"]

SCALE_VAR = "COX_SMOKE_TIMEOUT_SCALE"  # a worker's own factor on every phase smoke check's timeout
_SCALE_LOW, _SCALE_HIGH = 1.0, 10.0

Verdict = Literal["passed", "failed", "none", "reused"]
_PREFIX = "the phase smoke failed: "


@dataclass(frozen=True)
class Smoke:
    """One smoke: whether it passed, its verdict, why it failed ('' when it passed), whether that failure is a harness
    fault rather than the phase's, whether a pass is evidence a later lane at the same tip may reuse, and whether the
    failing checks' tails report an outage (`checks.failed_on_network`), which the worker refunds within a cap."""

    ok: bool
    verdict: Verdict
    reason: str = ""
    harness_fault: bool = False
    reusable: bool = False
    network_fault: bool = False


def skips_only(result: Mapping[str, object]) -> bool:
    """Whether a check result checked nothing: pytest's "no tests ran", or a run whose counts hold skips and no pass."""
    counts = result.get("counts")
    counted = counts if isinstance(counts, Mapping) else {}
    return result.get("outcome") == "skipped" or (bool(counted.get("skipped")) and not counted.get("passed"))


def outcome(results: Sequence[Mapping[str, object]], prefix: str = _PREFIX) -> Smoke:
    """The smoke `run_checks` gave as `results`: `none` with no checks, `passed` when every one passed (reusable
    unless one of them only skipped), else `failed` with the first failing check as its reason
    (`checks.quarantine_reason`) after `prefix`, marked a harness fault when a check could not run."""
    if not results:
        return Smoke(True, "none")
    reason = quarantine_reason(results)
    if reason is None:
        return Smoke(True, "passed", reusable=not any(skips_only(r) for r in results))
    return Smoke(False, "failed", prefix + reason, harness_fault=is_harness_fault(reason),
                 network_fault=failed_on_network(results))


def result_json(tip: str, cmds: Sequence[str], host: str, smoke: Smoke, results: Sequence[Mapping[str, object]],
                reused_from: str = "") -> dict[str, object]:
    """The `smoke` row's result: the tip, commands and host it ran on (what `reusable` matches on), the reason,
    whether it is a harness fault, whether its tails report an outage, whether it may be reused, and each check as
    `{name, passed, outcome, exit_code}`."""
    return {
        "tip": tip,
        "cmds": list(cmds),
        "host": host,
        "reason": smoke.reason,
        "harness_fault": smoke.harness_fault,
        "network_fault": smoke.network_fault,
        "reusable": smoke.reusable,
        "checks": [{"name": str(r.get("name") or ""), "passed": r.get("passed") is True,
                    "outcome": str(r.get("outcome") or ""), "exit_code": r.get("exit_code")} for r in results],
        **({"reused_from": reused_from} if reused_from else {}),
    }


def reusable(rows: Sequence[Mapping[str, object]], tip: str, cmds: Sequence[str],
             host: str) -> Mapping[str, object] | None:
    """The first stored `smoke` row (as `{run_id, ok, subject_sha, result_json}`) that passed on `host` at `tip` with
    exactly `cmds` and recorded itself `reusable`, or None. A `reused` row is never reusable itself: the run it names
    is. A row that names no host is never reused, and no host is `""`."""
    for row in rows:
        result = row.get("result_json")
        if not isinstance(result, Mapping) or result.get("reusable") is not True or not host:
            continue
        if (row.get("ok") in (1, True) and row.get("subject_sha") == tip and result.get("cmds") == list(cmds)
                and result.get("host") == host):
            return row
    return None


def scale_of(raw: str | None) -> tuple[float, str]:
    """The timeout factor `SCALE_VAR` states and the problem with it: unset or empty is 1.0 with none; a number from 1 to
    10 is itself; anything else (text, nan, below 1, above 10) is 1.0 and a problem naming the value."""
    text = (raw or "").strip()
    if not text:
        return 1.0, ""
    try:
        factor = float(text)
    except ValueError:
        factor = math.nan
    if _SCALE_LOW <= factor <= _SCALE_HIGH:  # false for nan
        return factor, ""
    return 1.0, f"{SCALE_VAR}={text!r} is not a number from {_SCALE_LOW:g} to {_SCALE_HIGH:g}, so no timeout is scaled"


def scale_timeouts(checks: Sequence[Mapping[str, object]], factor: float) -> list[dict[str, object]]:
    """New check entries whose `timeout` is the check's own, else `DEFAULT_CHECK_TIMEOUT_S`, times `factor`, rounded up
    to a whole second. A factor of 1.0 returns equal entries. The argument is not changed."""
    if factor == 1.0:
        return [dict(check) for check in checks]
    return [{**check, "timeout": math.ceil(round(check_timeout(check, DEFAULT_CHECK_TIMEOUT_S) * factor, 6))}
            for check in checks]
