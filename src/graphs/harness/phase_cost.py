"""What a phase is expected to cost, from its shape and from how long phases of that shape took before.

Pure: plain data in, plain data out. The store reads the shapes and the finished durations
(`store_phases.list_rows`); the rules are here, so a literal call tests each one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from statistics import median

SMALL_MAX_TASKS = 2  # a phase of this many tasks or fewer is small
MEDIUM_MAX_TASKS = 6  # more than small and up to this many is medium; more is large
FULL_SUITE = "full"  # the suite name a phase shape carries when its tip runs the full tree-gate suite
HEAVY_SMOKE_CLASS = "large"  # a smoke is heavy when the phase it runs on is this size


@dataclass(frozen=True)
class PhaseShape:
    """What a phase is made of: its task count, the suites it runs and whether it runs the phase smoke."""

    task_count: int
    suites: tuple[str, ...]
    runs_smoke: bool


@dataclass(frozen=True)
class Finished:
    """A finished phase: its shape and the seconds it took from claim to finish."""

    shape: PhaseShape
    duration_s: int


@dataclass(frozen=True)
class Estimate:
    """`expected_s` is 0.0 when no finished phase of a similar shape is known."""

    size_class: str
    heavy_smoke: bool
    full_suite: bool
    expected_s: float


def size_class(task_count: int) -> str:
    """small, medium or large, by task count alone."""
    if task_count <= SMALL_MAX_TASKS:
        return "small"
    if task_count <= MEDIUM_MAX_TASKS:
        return "medium"
    return "large"


def _full(shape: PhaseShape) -> bool:
    return FULL_SUITE in shape.suites


def _similar(a: PhaseShape, b: PhaseShape) -> bool:
    """Same size class, same smoke flag, same full-suite flag."""
    return (size_class(a.task_count), a.runs_smoke, _full(a)) == (size_class(b.task_count), b.runs_smoke, _full(b))


def estimate(shape: PhaseShape, history: Sequence[Finished]) -> Estimate:
    """The size class and flags of `shape`, and the median duration of the `history` entries of a similar shape."""
    size = size_class(shape.task_count)
    seen = [h.duration_s for h in history if _similar(h.shape, shape)]
    return Estimate(
        size_class=size,
        heavy_smoke=shape.runs_smoke and size == HEAVY_SMOKE_CLASS,
        full_suite=_full(shape),
        expected_s=float(median(seen)) if seen else 0.0,
    )


def as_dict(found: Estimate) -> dict[str, object]:
    """The estimate as the plain dict a phase row carries."""
    return dict(asdict(found))
