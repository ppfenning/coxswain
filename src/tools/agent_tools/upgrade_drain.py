"""The edge upgrade drains this machine's hosts row before the checkout moves and activates it after the restart.

A pure core (the verdict, the exit code, whether to activate, the printed lines) and a thin edge that writes the row through the store
CLI as `cox host drain` does and polls the live lanes as `cox host remove` reads them. The clock and the sleep are
passed in through `DrainIO`; the core never reads either.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from agent_tools import host_cmd

WAIT = "wait"
DRAINED = "drained"
TIMED_OUT = "timed_out"
FAILED = "failed"  # the draining write itself was refused

DRAIN_TIMEOUT_S = 1200.0  # 20min: under the timer unit's 30min TimeoutStartSec (upgrade_edge.SERVICE_TIMEOUT), which would kill a longer wait with the row left draining
POLL_S = 5.0

_NOT_CLAIMING = ("draining", "deploy_only")  # states in which the chair places no new lane on the host


def drain_verdict(state: str | None, live_runs: int | None, elapsed_s: float, timeout_s: float) -> str:
    """Drained once the row takes no new lane and no run is live on it; timed out when still not drained at the timeout.
    A row or a live count that could not be read (None) is never drained."""
    if state in _NOT_CLAIMING and live_runs == 0:
        return DRAINED
    return TIMED_OUT if elapsed_s >= timeout_s else WAIT


def was_active(state_before: str | None) -> bool:
    """Only a row that was active is written draining and activated afterwards; a host an operator drained or set deploy_only stays."""
    return state_before == "active"


def own_state(state: str | None, updated_by: str | None, edge_by: str) -> str | None:
    """A draining row the edge upgrade itself wrote (a run killed before it activated) is the upgrade's own, so it reads as active."""
    return "active" if state == "draining" and updated_by == edge_by else state


def release_on_noop(state: str | None, updated_by: str | None, edge_by: str, record: Mapping | None) -> bool:
    """Whether a run that moves nothing activates the row: it is draining, the edge upgrade wrote that (a run killed
    after its move, before it activated), and the last record is not one that left the row draining on purpose."""
    held_on_purpose = record is not None and record.get("outcome") in (NOT_ROLLED_BACK, ROLLBACK_FAILED)
    return state == "draining" and updated_by == edge_by and not held_on_purpose


def begin_outcome(verdict: str, state_before: str | None) -> tuple[int | None, bool]:
    """(exit code, whether the row is made active again) for a drain's verdict. The code is None when the upgrade goes on
    and 2 when it stops; only a timed-out drain of a row that was active gives the row back."""
    if verdict == DRAINED:
        return None, False
    return 2, verdict == TIMED_OUT and was_active(state_before)


UPGRADED = "upgraded"
NOTHING_MOVED = "nothing_moved"
ROLLED_BACK = "rolled_back"
NOT_ROLLED_BACK = "not_rolled_back"
ROLLBACK_FAILED = "rollback_failed"
RESYNC_OK = "resync_ok"
RESYNC_FAILED = "resync_failed"

ACTIVATE = "activate"
LEAVE = "leave"
NOTHING = "nothing"

_SAFE_ENDS = (UPGRADED, NOTHING_MOVED, ROLLED_BACK, RESYNC_OK)  # the units run code the store and the checkout agree on


def end_decision(state_before: str | None, outcome: str) -> str:
    """What the upgrade does with the row at its end. A row that was not active is never written; an active one is
    activated when the units run settled code and left draining otherwise (an unknown outcome is not settled)."""
    if not was_active(state_before):
        return NOTHING
    return ACTIVATE if outcome in _SAFE_ENDS else LEAVE


def live_run_count(lanes: Iterable[tuple[str, str | None]], host: str, local: str) -> int:
    """How many (run, lane host) pairs sit on `host`; a lane with no host ran on `local`, as `cox host remove` reads it."""
    return sum(1 for _run, lane_host in lanes if (local if lane_host in (None, local) else lane_host) == host)


def line_would_drain(host: str, state_before: str | None) -> str:
    if was_active(state_before):
        return f"would drain host {host} and wait for its live runs to end"
    return f"host {host} is {state_before}; would write no state and wait for its live runs to end"


def line_would_activate(host: str, state_before: str | None) -> str:
    return f"would activate host {host}" if was_active(state_before) else f"would leave host {host} {state_before}"


def line_no_row(host: str) -> str:
    return f"note: no hosts row for {host}; its lanes are not drained before the restart"


def line_unreachable(host: str) -> str:
    return f"refusing: the store cannot be read, so host {host} cannot be drained before the restart; nothing moved"


def line_timed_out(host: str, timeout_s: float, reactivated: bool) -> str:
    tail = f"host {host} is active again" if reactivated else f"host {host} is left as it was"
    return f"refusing: host {host} still has live runs after {int(timeout_s)}s; nothing moved; {tail}"


def line_write_refused(host: str, output: str) -> str:
    return f"refusing: setting host {host} draining failed ({output.strip() or 'no output'}); nothing moved"


def line_activation(host: str, ok: bool) -> str:
    if ok:
        return f"edge: host {host} is active again"
    return f"edge: warning: host {host} could not be set active; run `cox host activate {host}`"


def line_left_draining(host: str) -> str:
    return f"edge: host {host} is left draining; once it is safe to take lanes, run `cox host activate {host}`"


@dataclass(frozen=True)
class DrainIO:
    """The edge's seams, so the loop below runs on literals."""

    read_state: Callable[[str], tuple[bool, str | None]]  # (store reachable, the row's state, None with no row)
    live_runs: Callable[[str], int | None]  # None when the lanes could not be read: never counted as no live run
    write: Callable[[list[str]], tuple[int, str]]  # the store CLI runner
    now: Callable[[], float]
    sleep: Callable[[float], None]
    read_by: Callable[[str], str | None] = lambda host: None  # who last set the row's state, read once before the drain


def set_state(io: DrainIO, host: str, state: str, by: str) -> tuple[int, str]:
    """Edge. The same store write `cox host drain` and `cox host activate` make."""
    return io.write(host_cmd.set_state_argv(host, state, by))


def drain(io: DrainIO, host: str, state_before: str | None, by: str,
          timeout_s: float = DRAIN_TIMEOUT_S, poll_s: float = POLL_S) -> tuple[str, str]:
    """Edge. Writes the draining state when the row was active, then polls until `drain_verdict` is not wait.
    Returns the verdict (or FAILED) and the store's answer to a refused write."""
    if was_active(state_before):
        code, output = set_state(io, host, "draining", by)
        if code != 0:
            return FAILED, output
    start = io.now()
    while True:
        reachable, state = io.read_state(host)
        verdict = drain_verdict(state if reachable else None, io.live_runs(host), io.now() - start, timeout_s)
        if verdict != WAIT:
            return verdict, ""
        io.sleep(poll_s)


def activate(io: DrainIO, host: str, by: str) -> int:
    """Edge. Writes the active state back; the store CLI's exit code."""
    return set_state(io, host, "active", by)[0]
