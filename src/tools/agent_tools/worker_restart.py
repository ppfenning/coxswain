"""`cox worker restart --when-idle`: the pure core. Plain data in and out; the clock, the store and the service manager
belong to `cli_worker`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

POLL_S = 5.0  # seconds between store polls while the host still holds claims

Decision = Literal["wait", "restart", "give_up"]


class _Lane(Protocol):
    @property
    def run(self) -> str: ...

    @property
    def host(self) -> str | None: ...


@dataclass(frozen=True)
class Reading:
    """What one successful store read said: the hosts rows, the live lanes, the worker phase queue rows, and the store's
    own clock (`now`) that the lanes and phases were judged live against."""

    hosts: Sequence[Mapping[str, object]]
    lanes: Sequence[_Lane]
    phases: Sequence[Mapping[str, object]]
    now: str
    workers: Sequence[Mapping[str, object]] = ()


def claim_runs(worker: str, local: str, reading: Reading | None, host: str | None = None) -> list[str] | None:
    """The run names of the claims of `worker` as of the reading's store time, or None when that cannot be known: the store was unreadable or the worker's own hosts row (the one its capacity is read from) is gone.

    A claim is a live lane on `host` (default `local`; a lane with no host belongs to `local`, as in `cox host remove`;
    a lease with no run row yet is such a lane) or a phase claimed by `worker` with an unexpired lease and no live lane
    of its run, so a phase claimed and not yet launched counts. A claim with no run name yet is listed as an empty string."""
    if reading is None or not any(h.get("name") == worker for h in reading.hosts):
        return None
    where = host or local
    lanes = [lane.run for lane in reading.lanes if (local if lane.host in (None, local) else lane.host) == where]
    running = {lane.run for lane in reading.lanes}
    unlaunched = [
        str(p.get("run_id") or "") for p in reading.phases
        if p.get("state") == "claimed" and p.get("claimed_by") == worker and str(p.get("lease_until") or "") > reading.now
        and str(p.get("run_id") or "") not in running
    ]
    return lanes + unlaunched


def restart_target(name: str | None, local: str, reading: Reading | None, machine: str) -> str | None:
    """The worker whose hosts row a restart drains: `local` for no NAME or NAME `local`, else NAME when it is a registered worker
    started on the machine `machine`. None for any other name, or when the store could not be read."""
    if not name or name == local:
        return local
    if reading is None or not machine:
        return None
    return name if any(w.get("name") == name and w.get("machine_id") == machine for w in reading.workers) else None


def wait_decision(remaining: int | None, elapsed_s: float, timeout_s: float) -> Decision:
    """No claims left restarts, even at the deadline; claims left or unknown wait until `timeout_s`, then give up."""
    if remaining is not None and remaining <= 0:
        return "restart"
    return "give_up" if elapsed_s >= timeout_s else "wait"


def exit_code(timed_out: bool, restart_exit: int | None, activate_exit: int) -> int:
    """2 when the host could not be activated again, else 1 for a timeout or a failed restart, else 0."""
    if activate_exit != 0:
        return 2
    return 1 if timed_out or restart_exit not in (None, 0) else 0


def restart_argv(platform: str, unit: str, uid: int) -> list[str]:
    """The service manager's restart of the worker: the user systemd unit on linux, the launchd agent on darwin; empty elsewhere."""
    if platform == "linux":
        return ["systemctl", "--user", "restart", f"{unit}.service"]
    if platform == "darwin":
        return ["launchctl", "kickstart", "-k", f"gui/{uid}/{unit}"]
    return []


def step_line(step: str, host: str, detail: str) -> str:
    """One report line of the restart sequence: the step, the host, then the detail."""
    return f"{step} {host}: {detail}"


def _count(remaining: int) -> str:
    return f"{remaining} claim{'s' if remaining != 1 else ''}"


def wait_line(host: str, remaining: int | None) -> str:
    if remaining is None:
        return step_line("wait", host, "claims unknown, the store could not be read; still waiting")
    return step_line("wait", host, "no claims left" if remaining <= 0 else f"{_count(remaining)} left")


def timeout_line(host: str, remaining: int | None, timeout_s: float) -> str:
    held = "claims unknown (the store could not be read)" if remaining is None else f"{_count(remaining)} still held"
    return f"timeout {host}: {held} after {timeout_s:g}s; not restarted"


def mismatch_line(name: str, local: str) -> str:
    return (f"refused: {name} is neither this machine ({local}) nor a worker registered by it; the restart runs this "
            f"machine's own service unit, so only {local} or one of its workers can be drained and restarted from here")


def no_host_row_line(name: str) -> str:
    return f"refused: {name} has no hosts row, so its capacity cannot be drained; add it with `cox host add {name}`"


def unsupported_line(platform: str) -> str:
    return f"refused: no service manager known on {platform}; the worker restarts through systemd on linux and launchd on darwin"
