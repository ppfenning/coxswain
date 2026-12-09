"""`cox worker restart --when-idle`: the pure core. Plain data in and out; the clock, the store and the service manager
belong to `cli_worker`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

POLL_S = 5.0  # longer than run_store.LEASE_SNAPSHOT_S, so every poll reads the lease table afresh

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


def claim_runs(name: str, local: str, reading: Reading | None) -> list[str] | None:
    """The run names of the claims on host `name` as of the reading's store time, or None when that cannot be known: the store was unreadable or the host row is gone.

    A claim is a live lane (a lane with no host belongs to `local`, as in `cox host remove`; a lease with no run row
    yet is such a lane) or a phase `name` holds with an unexpired lease and no live lane of its run, so a phase claimed
    and not yet launched counts. A claim with no run name yet is listed as an empty string."""
    if reading is None or not any(h.get("name") == name for h in reading.hosts):
        return None
    lanes = [lane.run for lane in reading.lanes if (local if lane.host in (None, local) else lane.host) == name]
    running = {lane.run for lane in reading.lanes}
    unlaunched = [
        str(p.get("run_id") or "") for p in reading.phases
        if p.get("state") == "claimed" and p.get("claimed_by") == name and str(p.get("lease_until") or "") > reading.now
        and str(p.get("run_id") or "") not in running
    ]
    return lanes + unlaunched


def claims_held(name: str, local: str, reading: Reading | None) -> int | None:
    """How many claims `claim_runs` finds on host `name`; None when that cannot be known."""
    runs = claim_runs(name, local, reading)
    return None if runs is None else len(runs)


def status_line(row: Mapping[str, object], runs: Sequence[str]) -> str:
    """One host's line for `cox worker status`. `runs` is what `claim_runs` found. A draining host with claims shows their count and runs, one with none shows drained."""
    name, state = str(row.get("name")), str(row.get("state"))
    if state != "draining":
        return f"{name}  {state}"
    if not runs:
        return f"{name}  drained"
    held = ", ".join(r for r in runs if r) or "not launched yet"
    return f"{name}  draining  {len(runs)} claim{'' if len(runs) == 1 else 's'}: {held}"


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
    return (f"refused: {name} is not this machine ({local}); the restart runs this machine's own service unit, "
            f"so only {local} can be drained and restarted from here")


def unsupported_line(platform: str) -> str:
    return f"refused: no service manager known on {platform}; the worker restarts through systemd on linux and launchd on darwin"
