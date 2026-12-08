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

How a failed smoke ends depends on what failed. A failed check that ran (`ok` false, `harness_fault` false) is a
real failure, and the checks already re-ran a flake, so the row is `reviewable`: evidence for the phase review, which
a revision can fix. A review that approves the phase over such a failure is written as a quarantine
(`review_loop.recorded`), and a second consistent failure after a revision is reviewed again until the cap or the
budget quarantines the phase. A reviewable failure whose round never decided (the review hit a limit or a fault) goes
back to the queue, bounded by the attempt cap (`phase_pick.lane_verdict`). A harness fault (a check that could not run
or timed out, `checks.is_harness_fault`) goes to no review: the lane stops, and the worker sends the phase back to the
queue once; a second one at the same tip finishes it `failed`.

A row that ran also records how long the smoke took (`duration_s`) against the usual time (`usual_s`: the median of
the recent passed, non-reused, reusable smokes the same host ran with the same commands, of any phase, once it has
three), and `slow` when that is over three times it. The lane logs one line naming the host: a load or Docker problem
on the machine, which says nothing of the phase and changes no verdict. A host with fewer than three such smokes on
record has no usual time, so none of its smokes is `slow` yet. The flag stays on the smoke row, keyed by `host` (the
worker's name): the store has no per-host field for it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Literal, cast

from harness.checks import is_harness_fault, quarantine_reason

__all__ = ["Smoke", "outcome", "result_json", "reusable", "skips_only", "timing", "usual_s"]

Verdict = Literal["passed", "failed", "none", "reused"]
_PREFIX = "the phase smoke failed: "
_CHECK_EVIDENCE = ("output_tail", "failed", "flaky", "note", "log")


@dataclass(frozen=True)
class Smoke:
    """One smoke: whether it passed, its verdict, why it failed ('' when it passed), whether that failure is a harness
    fault rather than the phase's, whether a pass is evidence a later lane at the same tip may reuse, whether a failure
    is one the phase review judges (`reviewable`: it failed and is not a harness fault), and the ids that failed once
    and passed on the serial re-run (`flaky`: a pass, and still reusable)."""

    ok: bool
    verdict: Verdict
    reason: str = ""
    harness_fault: bool = False
    reusable: bool = False
    reviewable: bool = False
    flaky: tuple[str, ...] = ()


def _ids(value: object) -> tuple[str, ...]:
    """The test ids a check result's `flaky` or `failed` holds; `()` when it holds no list."""
    return tuple(str(i) for i in cast("Sequence[object]", value)) if isinstance(value, (list, tuple)) else ()


def _flaky_of(results: Sequence[Mapping[str, object]]) -> tuple[str, ...]:
    return tuple(i for r in results for i in _ids(r.get("flaky")))


def _check_row(r: Mapping[str, object]) -> dict[str, object]:
    """One check as the row keeps it: its verdict, plus the evidence keys it carries (`_CHECK_EVIDENCE`)."""
    base: dict[str, object] = {"name": str(r.get("name") or ""), "passed": r.get("passed") is True,
                               "outcome": str(r.get("outcome") or ""), "exit_code": r.get("exit_code")}
    return {**base, **{k: r[k] for k in _CHECK_EVIDENCE if r.get(k)}}


def skips_only(result: Mapping[str, object]) -> bool:
    """Whether a check result checked nothing: pytest's "no tests ran", or a run whose counts hold skips and no pass."""
    counts = result.get("counts")
    counted = counts if isinstance(counts, Mapping) else {}
    return result.get("outcome") == "skipped" or (bool(counted.get("skipped")) and not counted.get("passed"))


def outcome(results: Sequence[Mapping[str, object]], prefix: str = _PREFIX) -> Smoke:
    """The smoke `run_checks` gave as `results`: `none` with no checks, `passed` when every one passed (reusable
    unless one of them only skipped), else `failed` with the first failing check as its reason
    (`checks.quarantine_reason`) after `prefix` and every failed test id it does not already name, so the reason the
    worker queues or finishes the phase with names them all; marked a harness fault when a check could not run, and
    `reviewable` when it is not one."""
    if not results:
        return Smoke(True, "none")
    reason = quarantine_reason(results)
    if reason is None:
        return Smoke(True, "passed", reusable=not any(skips_only(r) for r in results), flaky=_flaky_of(results))
    fault = is_harness_fault(reason)
    failed = [i for r in results for i in _ids(r.get("failed"))]
    named = f"; failing tests: {', '.join(failed)}" if any(i not in reason for i in failed) else ""
    return Smoke(False, "failed", prefix + reason + named, harness_fault=fault, reviewable=not fault)


SLOW_FACTOR = 3  # a run is slow when it took more than this many times its host's usual
USUAL_MIN_ROWS = 3  # earlier timed runs a host needs before it has a usual


def usual_s(rows: Sequence[Mapping[str, object]], host: str, cmds: Sequence[str]) -> float | None:
    """The median `duration_s` of earlier passed, non-reused `smoke` rows run on `host` with exactly `cmds`, or None
    when fewer than three have one. No host has no usual. A pass that is not `reusable` only skipped (a docker-less
    run that ends in seconds), so it is no measure of a real run."""
    times = [
        float(d)
        for row in rows
        for result in [row.get("result_json")]
        if host and row.get("ok") in (1, True) and isinstance(result, Mapping) and not result.get("reused_from")
        and result.get("host") == host and result.get("cmds") == list(cmds) and result.get("reusable") is True
        for d in [result.get("duration_s")]
        if isinstance(d, int | float) and not isinstance(d, bool)
    ]
    return float(median(times)) if len(times) >= USUAL_MIN_ROWS else None


def timing(duration_s: float, usual: float | None) -> dict[str, object]:
    """A run's timing as the `smoke` row keeps it: `duration_s`, `usual_s`, and `slow`, true only when a usual exists
    and the run took more than three times it. Information only: it never says whether the smoke passed."""
    return {"duration_s": duration_s, "usual_s": usual, "slow": usual is not None and duration_s > SLOW_FACTOR * usual}


def result_json(tip: str, cmds: Sequence[str], host: str, smoke: Smoke, results: Sequence[Mapping[str, object]],
                reused_from: str = "", run_timing: Mapping[str, object] | None = None) -> dict[str, object]:
    """The `smoke` row's result: the tip, commands and host it ran on (what `reusable` matches on), the reason,
    whether it is a harness fault, may be reused or is reviewable, and each check as `{name, passed, outcome,
    exit_code}` plus its `output_tail`, `failed`, `flaky`, `note` and `log` when it has them (`log` is the full output,
    the run's artifact `checks/<phase>/@smoke/round-<round>/<n>.log`). `flakes` and `failed` list every flaky and every
    failed id across the checks. `run_timing` (`timing`) adds `duration_s`, `usual_s` and `slow`; a reused row has
    none."""
    return {
        "tip": tip,
        "cmds": list(cmds),
        "host": host,
        "reason": smoke.reason,
        "harness_fault": smoke.harness_fault,
        "reusable": smoke.reusable,
        "reviewable": smoke.reviewable,
        "flakes": list(_flaky_of(results)),
        "failed": [i for r in results for i in _ids(r.get("failed"))],
        "checks": [_check_row(r) for r in results],
        **({"reused_from": reused_from} if reused_from else {}),
        **(dict(run_timing) if run_timing else {}),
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
