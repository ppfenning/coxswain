"""The smoke rows the initiative review reads at the tip it judges: one row per smoke file the initiative adds or
changes, from the suite's own check rows where the suite selected the file and from one lane run where it did not.

Everything here is pure. The lane (`phase_lane._initiative_smoke_rows`) fetches the changed names and the suite's
stored result, runs the files `unrun_files` names, and passes the results in."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from harness import smoke_proof
from harness.lane_smoke import skips_only

__all__ = ["SmokeRow", "as_input", "failing_ids", "merge_rows", "row_from_check", "suite_at_tip", "suite_smoke_rows",
           "unrun_files"]

Status = Literal["passed", "failed", "skipped"]
Source = Literal["suite", "lane-run", "not-run"]

_FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.MULTILINE)


@dataclass(frozen=True)
class SmokeRow:
    """One smoke file at the tip: its status, the ids of the tests that failed in it, and who ran it."""

    path: str
    status: Status
    failing_ids: tuple[str, ...]
    source: Source


def failing_ids(path: str, tail: str) -> tuple[str, ...]:
    """The test ids under `path` that pytest's short summary in `tail` lists as FAILED or ERROR, first-seen order."""
    return tuple(dict.fromkeys(i for i in _FAILED_LINE.findall(tail) if i == path or i.startswith(path + "::")))


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def row_from_check(path: str, result: Mapping[str, object], source: Source) -> SmokeRow:
    """The row for `path` from one check result that ran it. A pass is `passed`, pytest's "no tests ran" or a run of
    skips only is `skipped`, and any other outcome is `failed`, carrying the ids its tail names."""
    skipped = skips_only(result)
    if result.get("passed") is True:
        return SmokeRow(path, "skipped" if skipped else "passed", (), source)
    if skipped and result.get("outcome") == "skipped":
        return SmokeRow(path, "skipped", (), source)
    return SmokeRow(path, "failed", failing_ids(path, _text(result.get("output_tail"))), source)


def suite_at_tip(stored_rows: Sequence[Mapping[str, object]], tip: str) -> tuple[list[Mapping[str, object]], list[str]]:
    """The checks and commands of the last stored suite row whose `subject_sha` is `tip`, paired by position. No row at
    `tip`, a stored shape that is not a list of checks and a list of commands, or lists of different lengths give
    `([], [])`: a stale or mismatched row is never read."""
    at_tip = [r for r in stored_rows if r.get("subject_sha") == tip]
    stored = at_tip[-1].get("result_json") if at_tip else None
    raw_checks = stored.get("checks") if isinstance(stored, Mapping) else None
    raw_cmds = stored.get("cmds") if isinstance(stored, Mapping) else None
    checks = [x for x in raw_checks if isinstance(x, Mapping)] if isinstance(raw_checks, list) else []
    cmds = [str(x) for x in raw_cmds] if isinstance(raw_cmds, list) else []
    return (checks, cmds) if len(checks) == len(cmds) else ([], [])


def suite_smoke_rows(checks: Sequence[Mapping[str, object]], cmds: Sequence[str]) -> list[SmokeRow]:
    """The rows the suite's own checks give: each smoke file a check's command names takes that check's result. `cmds`
    pairs with `checks` by position, as `lane_smoke.result_json` stores them; unpaired checks name no file."""
    paired = list(zip(cmds, checks, strict=True)) if len(cmds) == len(checks) else []
    rows = [row_from_check(path, check, "suite") for cmd, check in paired for path in smoke_proof.smoke_files(cmd)]
    return list({row.path: row for row in rows}.values())


def unrun_files(changed: Sequence[str], suite: Sequence[SmokeRow]) -> list[str]:
    """The changed smoke files the suite has no row for: what the caller still has to run."""
    have = {row.path for row in suite}
    return [path for path in changed if path not in have]


def merge_rows(changed: Sequence[str], suite: Sequence[SmokeRow], lane: Sequence[SmokeRow]) -> list[SmokeRow]:
    """One row per changed smoke file, in `changed` order. The suite's row wins over a lane run of the same file, and a
    file with neither is a `skipped` row sourced `not-run`: the lane never ran it, and the row says so."""
    by_path = {row.path: row for row in lane}
    by_path.update({row.path: row for row in suite})
    return [by_path.get(path) or SmokeRow(path, "skipped", (), "not-run") for path in changed]


def as_input(rows: Sequence[SmokeRow]) -> list[dict[str, object]]:
    """The review input's `smoke_rows`: a list of {path, status, failing_ids, source}."""
    return [{"path": r.path, "status": r.status, "failing_ids": list(r.failing_ids), "source": r.source} for r in rows]
