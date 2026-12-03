"""`cox worker restart --when-idle`: the pure core. Plain data in and out; the clock, the store and the service manager
belong to `cli_worker`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, Protocol

STEPS: tuple[str, ...] = ("drain", "wait", "restart", "activate")
POLL_S = 5.0  # longer than run_store.LEASE_SNAPSHOT_S, so every poll reads the lease table afresh
WORKER_UNIT = "coxswain-worker"  # the systemd user unit is `<this>.service`, the launchd agent's label is `<this>`

Decision = Literal["wait", "restart", "give_up"]


class _Lane(Protocol):
    @property
    def host(self) -> str | None: ...


def claims_held(name: str, local: str, lanes: Sequence[_Lane], row: Mapping[str, object] | None) -> int:
    """Live lanes on host `name`; a lane with no host belongs to `local`, as in `cox host remove`. A host with no row holds none."""
    if row is None:
        return 0
    return sum(1 for lane in lanes if (local if lane.host in (None, local) else lane.host) == name)


def wait_decision(remaining: int, elapsed_s: float, timeout_s: float) -> Decision:
    """No claims left restarts, even at the deadline; claims left wait until `timeout_s`, then give up."""
    if remaining <= 0:
        return "restart"
    return "give_up" if elapsed_s >= timeout_s else "wait"


def restart_argv(platform: str, unit: str, uid: int) -> list[str]:
    """The service manager's restart of the worker: the user systemd unit on linux, the launchd agent on darwin; empty elsewhere."""
    if platform == "linux":
        return ["systemctl", "--user", "restart", f"{unit}.service"]
    if platform == "darwin":
        return ["launchctl", "kickstart", "-k", f"gui/{uid}/{unit}"]
    return []


def step_line(step: str, host: str, detail: str) -> str:
    return f"{step} {host}: {detail}"


def wait_line(host: str, remaining: int) -> str:
    return step_line("wait", host, "no claims left" if remaining <= 0 else f"{remaining} claim{'s' if remaining != 1 else ''} left")


def timeout_line(host: str, remaining: int, timeout_s: float) -> str:
    return f"timeout {host}: {remaining} claim{'s' if remaining != 1 else ''} still held after {timeout_s:g}s; not restarted"


def restart_failed_line(host: str, code: int) -> str:
    return f"restart {host}: failed with exit {code}"


def refusal_line() -> str:
    return "refused: a plain restart kills the worker's lanes and every phase it holds loses an attempt; pass --when-idle to drain first"


def unsupported_line(platform: str) -> str:
    return f"refused: no service manager known on {platform}; the worker restarts through systemd on linux and launchd on darwin"
