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

__all__ = ["SmokeRow", "as_input", "changed_smoke_files", "failing_ids", "merge_rows", "row_from_check",
           "suite_smoke_rows", "unrun_files"]

Status = Literal["passed", "failed", "skipped"]
Source = Literal["suite", "lane-run"]

_FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.MULTILINE)


@dataclass(frozen=True)
class SmokeRow:
    """One smoke file at the tip: its status, the ids of the tests that failed in it, and who ran it."""

    path: str
    status: Status
    failing_ids: tuple[str, ...]
    source: Source


def changed_smoke_files(names: Sequence[str]) -> list[str]:
    """The `smoke/test_<name>.py` paths among `names` (`git diff --name-only` lines), sorted, each once."""
    return sorted(set(smoke_proof.smoke_files(*names)))


def failing_ids(path: str, tail: str) -> tuple[str, ...]:
    """The test ids under `path` that pytest's short summary in `tail` lists as FAILED or ERROR, first-seen order."""
    return tuple(dict.fromkeys(i for i in _FAILED_LINE.findall(tail) if i == path or i.startswith(path + "::")))


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _counts(result: Mapping[str, object]) -> Mapping[str, object]:
    counts = result.get("counts")
    return counts if isinstance(counts, Mapping) else {}


def row_from_check(path: str, result: Mapping[str, object], source: Source) -> SmokeRow:
    """The row for `path` from one check result that ran it. A pass is `passed`, pytest's "no tests ran" or a run of
    skips only is `skipped`, and any other outcome is `failed`, carrying the ids its tail names."""
    counts = _counts(result)
    skipped = result.get("outcome") == "skipped" or (bool(counts.get("skipped")) and not counts.get("passed"))
    if result.get("passed") is True:
        return SmokeRow(path, "skipped" if skipped else "passed", (), source)
    if skipped:
        return SmokeRow(path, "skipped", (), source)
    return SmokeRow(path, "failed", failing_ids(path, _text(result.get("output_tail"))), source)


def suite_smoke_rows(checks: Sequence[Mapping[str, object]], cmds: Sequence[str]) -> list[SmokeRow]:
    """The rows the suite's own checks give: each smoke file a check's command names takes that check's result. `cmds`
    pairs with `checks` by position, as `lane_smoke.result_json` stores them; unpaired checks name no file."""
    paired = list(zip(cmds, checks, strict=True)) if len(cmds) == len(checks) else []
    rows = [row_from_check(path, check, "suite") for cmd, check in paired for path in smoke_proof.smoke_files(cmd)]
    return list({row.path: row for row in rows}.values())


def unrun_files(changed: Sequence[str], suite: Sequence[SmokeRow], lane: Sequence[SmokeRow]) -> list[str]:
    """The changed smoke files neither the suite nor the lane has a row for: what the caller still has to run."""
    have = {row.path for row in (*suite, *lane)}
    return [path for path in changed if path not in have]


def merge_rows(changed: Sequence[str], suite: Sequence[SmokeRow], lane: Sequence[SmokeRow]) -> list[SmokeRow]:
    """One row per changed smoke file, in `changed` order. The suite's row wins over a lane run of the same file, and a
    file with neither is a `skipped` lane-run row, never an absent one."""
    by_path = {row.path: row for row in lane}
    by_path.update({row.path: row for row in suite})
    return [by_path.get(path) or SmokeRow(path, "skipped", (), "lane-run") for path in changed]


def as_input(rows: Sequence[SmokeRow]) -> list[dict[str, object]]:
    """The review input's `smoke_rows`: a list of {path, status, failing_ids, source}."""
    return [{"path": r.path, "status": r.status, "failing_ids": list(r.failing_ids), "source": r.source} for r in rows]
