"""Whether the forge answers, so a worker claims nothing while it does not.

A pure policy over plain data (`due`, `claiming_allowed`, `step`, `classify`) and one thin edge (`run_probe`) that lists
the remote of a checkout's origin under a short bound. The checkout is the one a launch fetches in; with none found the
probe cannot run and says so. Only a failure a network marker or a timeout explains blocks
claiming; any other failure (git missing, no origin, a refused login) is logged by the caller and allows it, so a probe
that cannot run never stalls a worker for good. The marker set is `harness.network_fault`'s."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from agent_tools import repo_path
from core import bounded_proc
from harness import network_fault

INTERVAL_S = 60.0  # how long a probe's answer stands before the next one
PROBE_TIMEOUT_S = 8.0
REPO_ENV = "COXSWAIN_FORGE_PROBE_REPO"  # overrides the checkout whose origin is listed; the default is the launch's checkout
INTERVAL_ENV = "COXSWAIN_FORGE_PROBE_INTERVAL_S"
_DETAIL_MAX = 120


@dataclass(frozen=True)
class Probe:
    ok: bool
    network: bool  # a failure the network or a timeout explains
    detail: str  # one line


@dataclass(frozen=True)
class State:
    last: Probe | None = None
    at: float | None = None  # the clock reading of the last probe


def _one_line(text: str, fallback: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return (lines[-1] if lines else fallback)[:_DETAIL_MAX]


def classify(returncode: int, text: str) -> Probe:
    """The probe of a listing that exited `returncode` printing `text` (its stderr)."""
    if returncode == 0:
        return Probe(True, False, "origin answered")
    if returncode == bounded_proc.TIMEOUT_RETURNCODE:
        return Probe(False, True, f"origin listing timed out after {PROBE_TIMEOUT_S:g}s")
    network = network_fault.is_network_error(text)
    return Probe(False, network, _one_line(text, f"git exited {returncode}"))


def due(state: State, now: float, interval_s: float) -> bool:
    return state.at is None or now - state.at >= interval_s


def claiming_allowed(state: State) -> bool:
    return state.last is None or state.last.ok or not state.last.network


def step(state: State, now: float, interval_s: float, probe: Callable[[], Probe]) -> State:
    """`state` itself while its answer stands; otherwise a state holding a fresh `probe()` taken at `now`."""
    return State(probe(), now) if due(state, now, interval_s) else state


def interval_of(env: Mapping[str, str]) -> float:
    """The re-probe interval: `INTERVAL_ENV` when it holds a positive number, else `INTERVAL_S`."""
    try:
        value = float(env.get(INTERVAL_ENV, ""))
    except ValueError:
        return INTERVAL_S
    return value if value > 0 else INTERVAL_S


def default_target(env: Mapping[str, str], checkout: str | None) -> str | None:
    """The checkout whose origin is listed: `REPO_ENV` when it is set, else `checkout` (the coxswain checkout a launch
    fetches in), else None. Never a path that is not a checkout."""
    return env.get(REPO_ENV) or checkout or None


def run_probe(repo: str | None, timeout_s: float = PROBE_TIMEOUT_S) -> Probe:
    """Edge. One `git ls-remote origin HEAD` in `repo`, bounded by `timeout_s`; a probe that cannot run when `repo` is None."""
    if not repo:
        return Probe(False, False, f"the probe cannot run: no coxswain checkout found (set {REPO_ENV})")
    argv = repo_path.git_argv(repo, os.path.expanduser("~"), "ls-remote", "origin", "HEAD")
    try:
        done = bounded_proc.completed(argv, timeout=timeout_s, capture_output=True, text=True,
                                      env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError) as exc:
        return Probe(False, False, _one_line(f"{type(exc).__name__}: {exc}", "the probe could not run"))
    return classify(done.returncode, done.stderr or "")
