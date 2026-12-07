"""The capacity record a host beat stores in `versions_json`: what this machine has free to take another lane."""

from __future__ import annotations

CAPACITY_KEY = "capacity"

__all__ = ["CAPACITY_KEY", "capacity_record"]


def capacity_record(
    cores: int | None, free_mem_mb: float | None, load_avg: float | None,
    lanes_busy: int | None, lanes_configured: int | None,
) -> dict[str, float | int | None]:
    """Cores, free memory in MB, 1-minute load average, lanes busy and lanes free. A reading that is missing is None,
    never 0. `lanes_free` is configured minus busy, floored at 0, and None when either lane count is."""
    free = None if lanes_busy is None or lanes_configured is None else max(lanes_configured - lanes_busy, 0)
    return {
        "cores": cores, "free_mem_mb": free_mem_mb, "load_avg": load_avg,
        "lanes_busy": lanes_busy, "lanes_free": free,
    }
