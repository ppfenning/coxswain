"""Whether the forge answers, so a worker claims nothing while it does not.

A pure policy over plain data (`due`, `claiming_allowed`, `step`, `classify`) and one thin edge (`run_probe`) that lists
the remote of a checkout's origin under a short bound. Only a failure a network marker or a timeout explains blocks
claiming; any other failure (git missing, no origin, a refused login) is logged by the caller and allows it, so a probe
that cannot run never stalls a worker for good. The marker set is this module's own."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from core import bounded_proc

INTERVAL_S = 60.0  # how long a probe's answer stands before the next one
PROBE_TIMEOUT_S = 8.0
REPO_ENV = "COXSWAIN_FORGE_PROBE_REPO"  # the checkout whose origin is listed; this module's own checkout by default
INTERVAL_ENV = "COXSWAIN_FORGE_PROBE_INTERVAL_S"
_DETAIL_MAX = 120

# Lowercase substrings of git's stderr that say the network, not the repository, is why the listing failed.
NETWORK_MARKERS = (
    "could not resolve host",
    "temporary failure in name resolution",
    "name or service not known",
    "connection refused",
    "connection timed out",
    "connection reset",
    "failed to connect",
    "unable to connect",
    "could not connect",
    "network is unreachable",
    "no route to host",
    "operation timed out",
    "ssh: connect to host",
)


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
    network = any(marker in text.lower() for marker in NETWORK_MARKERS)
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


def run_probe(repo: str | None = None, timeout_s: float = PROBE_TIMEOUT_S) -> Probe:
    """Edge. One `git ls-remote origin HEAD` in `repo` (`REPO_ENV`, else this module's checkout), bounded by `timeout_s`."""
    where = repo or os.environ.get(REPO_ENV) or str(Path(__file__).resolve().parent)
    argv = ["git", "-C", where, "ls-remote", "origin", "HEAD"]
    try:
        done = bounded_proc.completed(argv, timeout=timeout_s, capture_output=True, text=True,
                                      env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError) as exc:
        return Probe(False, False, _one_line(f"{type(exc).__name__}: {exc}", "the probe could not run"))
    return classify(done.returncode, done.stderr or "")
