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
the same tip finishes it `failed`. A smoke file a review names is not the level gate (`gated`): its failed check is
in the row the next review reads, and the lane goes on to that review.
"""

from __future__ import annotations

import math
import posixpath
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import dropwhile, pairwise
from typing import Literal

from harness.checks import (
    DEFAULT_CHECK_TIMEOUT_S,
    check_timeout,
    failed_on_network,
    is_harness_fault,
    quarantine_reason,
)
from harness.smoke_proof import smoke_command

__all__ = ["NAMED_CHECK", "SCALE_VAR", "Smoke", "gated", "named_failed", "named_smoke_checks", "outcome", "result_json",
           "reusable", "runs_whole_smoke", "scale_of", "scale_timeouts", "skips_only", "suite_timeout_grants",
           "with_suite_timeout"]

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


NAMED_CHECK = "named-smoke"  # the check a named smoke file runs as; the level gate never fails on it
NAMED_SMOKE_TIMEOUT_S = 900  # two named smoke files took 274 s together; the 600 s default leaves little slack


def named_smoke_checks(level_checks: Sequence[Mapping[str, object]], files: Sequence[str]) -> list[dict[str, object]]:
    """`level_checks`, then one `named-smoke` check running `files`: the `smoke/test_<name>.py` files the phase's goal
    or an earlier round names that exist at the tip, kept by the lane. Nothing is added when `files` is empty or a level
    check already runs that line, so a phase whose level gate lists nothing still smokes the files its review names."""
    command = smoke_command(files)
    own = [dict(check) for check in level_checks]
    if command is None or any(check.get("cmd") == command for check in own):
        return own
    return [*own, {"name": NAMED_CHECK, "cmd": command, "timeout": NAMED_SMOKE_TIMEOUT_S}]


def gated(results: Sequence[Mapping[str, object]]) -> Smoke:
    """The smoke the lane gates on: the level checks decide `ok`. A failed `named-smoke` check never fails it and makes
    a pass not reusable; it sets the verdict (`passed` or `failed`, never `none`) only when no level check ran.
    The row then holds `ok=True` with `verdict="failed"`; `reusable` is False, and the review reads each check's
    `passed`, so nothing reads that pair as a pass."""
    smoke = outcome([r for r in results if r.get("name") != NAMED_CHECK])
    failed = named_failed(results)
    if smoke.verdict == "none" and any(r.get("name") == NAMED_CHECK for r in results):
        return Smoke(True, "failed" if failed else "passed")
    return replace(smoke, reusable=False) if failed else smoke


def named_failed(results: Sequence[Mapping[str, object]]) -> bool:
    """Whether a `named-smoke` check in `results` did not pass."""
    return any(r.get("name") == NAMED_CHECK and r.get("passed") is not True for r in results)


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


_TAIL_LINES = 12
_TAIL_CHARS = 600


def check_tail(result: Mapping[str, object]) -> str:
    """The last lines of a check's `excerpt`, else its `output_tail`, at most `_TAIL_CHARS` characters."""
    text = str(result.get("excerpt") or "").strip() or str(result.get("output_tail") or "").strip()
    return "\n".join(text.splitlines()[-_TAIL_LINES:])[-_TAIL_CHARS:]


def _check_row(result: Mapping[str, object]) -> dict[str, object]:
    """One check as stored: `{name, passed, outcome, exit_code}`, its `counts` when it has any, and the `output_tail` of
    one that did not pass (the key `artifacts.scrub_tails` scrubs before the row is stored)."""
    counts = result.get("counts")
    tail = "" if result.get("passed") is True else check_tail(result)
    return {"name": str(result.get("name") or ""), "passed": result.get("passed") is True,
            "outcome": str(result.get("outcome") or ""), "exit_code": result.get("exit_code"),
            **({"counts": dict(counts)} if isinstance(counts, Mapping) and counts else {}),
            **({"output_tail": tail} if tail else {})}


def result_json(tip: str, cmds: Sequence[str], host: str, smoke: Smoke, results: Sequence[Mapping[str, object]],
                reused_from: str = "") -> dict[str, object]:
    """The `smoke` row's result: the tip, commands and host it ran on (what `reusable` matches on), the reason,
    whether it is a harness fault, whether its tails report an outage, whether it may be reused, and each check
    (`_check_row`)."""
    return {
        "tip": tip,
        "cmds": list(cmds),
        "host": host,
        "reason": smoke.reason,
        "harness_fault": smoke.harness_fault,
        "network_fault": smoke.network_fault,
        "reusable": smoke.reusable,
        "checks": [_check_row(r) for r in results],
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


_VALUE_OPTIONS = frozenset({"-m", "-k", "-p", "-c", "-o", "-n", "--deselect", "--ignore", "--junitxml", "--maxfail",
                            "--durations", "--rootdir", "--confcutdir"})  # pytest options that take the next word


_PYTHON = re.compile(r"python[\d.]*")


def _pytest_words(words: Sequence[str]) -> list[str] | None:
    """`words` from `pytest` on when the command is `pytest`, `python -m pytest` (any `python3.N`) or
    `uv run [--option ...] pytest`, else None."""
    head = posixpath.basename(words[0]) if words else ""
    if head == "pytest":
        return ["pytest", *words[1:]]
    if _PYTHON.fullmatch(head) and words[1:3] == ["-m", "pytest"]:
        return ["pytest", *words[3:]]
    if head == "uv" and words[1:2] == ["run"]:
        after_options = list(dropwhile(lambda w: w.startswith("-"), words[2:]))
        return ["pytest", *after_options[1:]] if after_options[:1] == ["pytest"] else None
    return None


def runs_whole_smoke(cmd: str) -> bool:
    """Whether `cmd` is one `pytest` run of the whole `smoke` directory: a path argument `smoke` or `smoke/` and none
    to a file or node under it. `python -m pytest` and `uv run [--option ...] pytest` are `pytest`. A marker
    expression or a report flag does not narrow it; a `&&` chain is not one run."""
    try:
        words = _pytest_words(shlex.split(cmd))
    except ValueError:
        return False
    if words is None or "&&" in words:
        return False
    paths = [w for prev, w in pairwise(words) if prev not in _VALUE_OPTIONS and not w.startswith("-")]
    narrowed = any(w.startswith("smoke/") and w != "smoke/" for w in paths)
    return not narrowed and any(w in ("smoke", "smoke/") for w in paths)


def with_suite_timeout(checks: Sequence[Mapping[str, object]],
                       level_checks: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """New check entries in which a whole-smoke check takes the larger of its own `timeout` (else
    `DEFAULT_CHECK_TIMEOUT_S`) and the timeout of the first whole-smoke check of `level_checks` (the phase smoke).
    Without such a level check, or when the check's own is not smaller, an entry is unchanged."""
    suite = next((check_timeout(c, DEFAULT_CHECK_TIMEOUT_S) for c in level_checks
                  if runs_whole_smoke(str(c.get("cmd", "")))), None)

    def entry(check: Mapping[str, object]) -> dict[str, object]:
        if suite is None or not runs_whole_smoke(str(check.get("cmd", ""))):
            return dict(check)
        return {**check, "timeout": suite} if suite > check_timeout(check, DEFAULT_CHECK_TIMEOUT_S) else dict(check)

    return [entry(check) for check in checks]


def suite_timeout_grants(before: Sequence[Mapping[str, object]], granted: Sequence[Mapping[str, object]],
                         final: Sequence[Mapping[str, object]]) -> list[tuple[str, int]]:
    """The (name, seconds) of each check whose timeout `with_suite_timeout` raised: `before` and `granted` are the
    checks and its result, `final` the same entries after the factor, so the seconds are what the check got."""
    return [(str(old.get("name", old.get("cmd", ""))), check_timeout(last, DEFAULT_CHECK_TIMEOUT_S))
            for old, new, last in zip(before, granted, final, strict=True)
            if check_timeout(new, DEFAULT_CHECK_TIMEOUT_S) > check_timeout(old, DEFAULT_CHECK_TIMEOUT_S)]


def scale_timeouts(checks: Sequence[Mapping[str, object]], factor: float) -> list[dict[str, object]]:
    """New check entries whose `timeout` is the check's own, else `DEFAULT_CHECK_TIMEOUT_S`, times `factor`, rounded up
    to a whole second. A factor of 1.0 returns equal entries. The argument is not changed."""
    if factor == 1.0:
        return [dict(check) for check in checks]
    return [{**check, "timeout": math.ceil(round(check_timeout(check, DEFAULT_CHECK_TIMEOUT_S) * factor, 6))}
            for check in checks]
