"""The rule that splits a host's cores among the lanes of a local epic launch.

Pure: the cpu count and the environment are parameters, so nothing here reads the machine.
"""

from __future__ import annotations

from collections.abc import Mapping

LANE_CAPACITY_VAR = "COX_LANE_CAPACITY"  # set by the tools side on a local epic launch
XDIST_VAR = "PYTEST_XDIST_AUTO_NUM_WORKERS"


def lane_workers(cores: int, capacity: int) -> int:
    """Floor of cores // capacity, never below 1; a cores or capacity below 1 counts as 1."""
    return max(1, max(cores, 1) // max(capacity, 1))


def _positive_int(text: str | None) -> int | None:
    try:
        value = int((text or "").strip())
    except ValueError:
        return None
    return value if value >= 1 else None


def task_gate_workers(cores: int, capacity: int, tasks: int) -> tuple[int, int]:
    """(a sibling task check's workers, a lone gate check's workers) for `capacity` lanes building `tasks` tasks each."""
    return lane_workers(cores, capacity * max(tasks, 1)), lane_workers(cores, capacity)


def lane_workers_from(environ: Mapping[str, str], cores: int, max_parallel: int = 1) -> int | None:
    """A task check's workers under the stated capacity and max_parallel; None for one lone check with no capacity."""
    capacity = _positive_int(environ.get(LANE_CAPACITY_VAR))
    if capacity is None and max_parallel < 2:
        return None
    return lane_workers(cores, (capacity or 1) * max(max_parallel, 1))


def workers_env(environ: Mapping[str, str], workers: int) -> dict[str, str]:
    """An operator's explicit XDIST_VAR wins, so an already-set one yields no override."""
    return {} if XDIST_VAR in environ else {XDIST_VAR: str(workers)}


def check_env(environ: Mapping[str, str], cores: int, capacity: int | None) -> dict[str, str] | None:
    """The full child environment for a check spawn; None without a capacity of 1 or more, so the caller changes nothing."""
    if capacity is None or capacity < 1:
        return None
    return {**environ, **workers_env(environ, lane_workers(cores, capacity))}


def stated_check_env(environ: Mapping[str, str], cores: int) -> dict[str, str] | None:
    """`check_env` over the capacity LANE_CAPACITY_VAR states in `environ`; None when it states no valid one."""
    return check_env(environ, cores, _positive_int(environ.get(LANE_CAPACITY_VAR)))
