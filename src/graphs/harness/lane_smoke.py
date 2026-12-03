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
A real failure that names its failing tests (`-rfEs` prints their ids) is `reviewable`: the lane goes on to the phase
review with the row as evidence, and an `approve` of a round whose smoke is red is held as a `revise`
(`review_loop.held_by_smoke`), so a revision fixes it. `checks.run_checks` has already re-run those tests once, serially;
a failure whose tests all passed then is not a failure, and its row names them in `flaky`. Any other real failure
finishes the phase `failed` at once, since a retry would run the same commands on the same tip. A harness fault (a check
that could not run, `checks.is_harness_fault`) goes back to the queue once; a second one at the same tip finishes it
`failed`.

A row also records how long the smoke took (`duration_s`) against the usual time (`usual_s`: the median of this phase's
earlier passed smokes on the same host), and `slow` when that is over three times it. The lane logs a `slow on host`
line naming the host: a load or Docker problem on the machine, which says nothing of the phase and changes no verdict.
The first smoke of a phase on a host has no usual time, so it is never `slow`.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from harness.checks import is_harness_fault, quarantine_reason

__all__ = ["Smoke", "named_test_ids", "outcome", "result_json", "reusable", "skips_only", "slow", "usual_s"]

Verdict = Literal["passed", "failed", "none", "reused"]
_PREFIX = "the phase smoke failed: "
SLOW_FACTOR = 3.0  # a smoke over this many times its usual duration is flagged on the host
_TAIL_LINES, _TAIL_CHARS = 30, 1500  # the end of a failed check's output a smoke row keeps


@dataclass(frozen=True)
class Smoke:
    """One smoke: whether it passed, its verdict, why it failed ('' when it passed), whether that failure is a harness
    fault rather than the phase's, whether a pass is evidence a later lane at the same tip may reuse, whether a failure
    names its failing tests and so goes to the phase review, and the tests that failed once and passed on the re-run."""

    ok: bool
    verdict: Verdict
    reason: str = ""
    harness_fault: bool = False
    reusable: bool = False
    reviewable: bool = False
    flaky: tuple[str, ...] = ()


_NAMED_RE = re.compile(r"^(?:FAILED|ERROR) (\S+::.*?)(?: - .*)?$", re.MULTILINE)


def named_test_ids(output: str) -> list[str]:
    """Node ids from pytest `FAILED <id>` and `ERROR <id>` lines (`-rfE`), in order and unique. Unlike
    `checks.failed_test_ids`, an error does not hide the failures: a rerun by id is `run_checks`'s concern, naming is not."""
    return list(dict.fromkeys(_NAMED_RE.findall(output)))


def failing_tests(result: Mapping[str, object]) -> list[str]:
    """The test ids a failed check names: `failed_ids` when the lane read them from the check's full log (the
    `output_tail` keeps only the last 2000 characters), else the ones its `output_tail` names; `[]` when it names none."""
    if result.get("passed") is True:
        return []
    ids = result.get("failed_ids")
    return [str(t) for t in ids] if isinstance(ids, list) and ids else named_test_ids(str(result.get("output_tail") or ""))


def _flaky(results: Sequence[Mapping[str, object]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(t) for r in results for t in _listed(r.get("flaky"))))


def _listed(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def slow(duration_s: float, usual: float, factor: float = SLOW_FACTOR) -> bool:
    """Whether a smoke of `duration_s` took more than `factor` times the `usual` seconds; never without a usual time."""
    return usual > 0 and duration_s > factor * usual


def usual_s(rows: Sequence[Mapping[str, object]], host: str) -> float:
    """The median `duration_s` of the passed smokes `host` ran in `rows` (stored `smoke` rows); 0 with none. A reused
    row ran nothing, and a row that recorded no duration says nothing."""
    seen = [float(d) for r in rows
            if r.get("ok") in (1, True) and isinstance(res := r.get("result_json"), Mapping)
            and res.get("host") == host and not res.get("reused_from")
            and isinstance(d := res.get("duration_s"), int | float) and d > 0]
    return statistics.median(seen) if seen else 0.0


def _tail(result: Mapping[str, object]) -> str:
    text = str(result.get("output_tail") or "").strip()
    return "\n".join(text.splitlines()[-_TAIL_LINES:])[-_TAIL_CHARS:]


def skips_only(result: Mapping[str, object]) -> bool:
    """Whether a check result checked nothing: pytest's "no tests ran", or a run whose counts hold skips and no pass."""
    counts = result.get("counts")
    counted = counts if isinstance(counts, Mapping) else {}
    return result.get("outcome") == "skipped" or (bool(counted.get("skipped")) and not counted.get("passed"))


def outcome(results: Sequence[Mapping[str, object]], prefix: str = _PREFIX) -> Smoke:
    """The smoke `run_checks` gave as `results`: `none` with no checks, `passed` when every one passed (reusable
    unless one of them only skipped or went flaky), else `failed` with the first failing check as its reason
    (`checks.quarantine_reason`) after `prefix`, marked a harness fault when a check could not run, and `reviewable`
    when it is not one and a failed check names its failing tests."""
    if not results:
        return Smoke(True, "none")
    reason = quarantine_reason(results)
    flaky = _flaky(results)
    if reason is None:
        return Smoke(True, "passed", reusable=not flaky and not any(skips_only(r) for r in results), flaky=flaky)
    fault = is_harness_fault(reason)
    return Smoke(False, "failed", prefix + reason, harness_fault=fault,
                 reviewable=not fault and any(failing_tests(r) for r in results))


def result_json(tip: str, cmds: Sequence[str], host: str, smoke: Smoke, results: Sequence[Mapping[str, object]],
                reused_from: str = "", duration_s: float = 0.0, usual: float = 0.0) -> dict[str, object]:
    """The `smoke` row's result: the tip, commands and host it ran on (what `reusable` matches on), the reason,
    whether it is a harness fault, may be reused or is reviewable, the tests that went flaky, how long it took
    against the usual time and whether that is `slow`, and each check as `{name, passed, outcome, exit_code}`. A
    failed check also carries `failed_tests`, the `output_tail` of its output and its `log` (the full output, which the
    run's artifacts hold as `checks/<phase>/@smoke/round-<round>/<n>.log`: `artifacts._of_row`)."""
    return {
        "tip": tip,
        "cmds": list(cmds),
        "host": host,
        "reason": smoke.reason,
        "harness_fault": smoke.harness_fault,
        "reusable": smoke.reusable,
        "reviewable": smoke.reviewable,
        "flaky": list(smoke.flaky),
        "duration_s": round(duration_s, 2),
        "usual_s": round(usual, 2),
        "slow": slow(duration_s, usual),
        "checks": [{"name": str(r.get("name") or ""), "passed": r.get("passed") is True,
                    "outcome": str(r.get("outcome") or ""), "exit_code": r.get("exit_code"),
                    **({"flaky": [str(t) for t in _listed(r.get("flaky"))]} if r.get("flaky") else {}),
                    **({"failed_tests": failing_tests(r), "output_tail": _tail(r),
                        **({"log": str(r["log"])} if r.get("log") else {})}
                       if r.get("passed") is not True and r.get("output_tail") else {})} for r in results],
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
