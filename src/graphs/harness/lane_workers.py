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


def lane_share(cores: int, capacity: int | None, parallel: int) -> int:
    """Workers one check gets: cores over capacity times the tasks building at once; no capacity counts as 1."""
    return lane_workers(cores, (capacity or 1) * max(parallel, 1))


def stated_capacity(environ: Mapping[str, str]) -> int | None:
    """The lane capacity LANE_CAPACITY_VAR states; None when it is absent, empty, non-numeric, 0 or negative."""
    try:
        value = int(environ.get(LANE_CAPACITY_VAR, "").strip())
    except ValueError:
        return None
    return value if value >= 1 else None


def lane_workers_from(environ: Mapping[str, str], cores: int, max_parallel: int) -> int | None:
    """Workers per check: cores over the stated capacity times max_parallel; None for one lone check with no capacity.

    A task check passes the tasks building at once. A gate check (level, smoke, suite) passes 1, as it runs alone."""
    capacity = stated_capacity(environ)
    return None if capacity is None and max_parallel < 2 else lane_share(cores, capacity, max_parallel)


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
    return check_env(environ, cores, stated_capacity(environ))
