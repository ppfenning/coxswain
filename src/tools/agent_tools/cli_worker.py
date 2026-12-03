"""`cox worker restart`: drain this host, wait for its lanes to end, restart the worker, activate the host again."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable

from agent_tools import worker_restart
from agent_tools.cli_common import _now_iso
from agent_tools.cli_host import _host_store_write
from agent_tools.cli_lazy import host_cmd, run_store
from agent_tools.cli_runs import _leader_runs_dir_or_refuse
from agent_tools.cli_runs_fetch import _holder_label


def _run_argv(argv: list[str]) -> int:
    """Edge: the service manager's exit code; a tool that is missing or hangs is code 127."""
    try:
        return subprocess.run(argv, timeout=120).returncode
    except (OSError, subprocess.SubprocessError):
        return 127


def _set_state(a: argparse.Namespace, name: str, state: str) -> int:
    """The `host drain` or `host activate` store write; its row JSON stays out of the step lines, a refusal is printed."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = _host_store_write(a, host_cmd.set_state_argv(name, state, _holder_label(a)))
    if code != 0:
        print(out.getvalue().strip())
    return code


def _activate_again(a: argparse.Namespace, name: str) -> int:
    code = _set_state(a, name, "active")
    print(worker_restart.step_line("activate", name, "active again" if code == 0 else f"could not activate, store exit {code}"))
    return code


def _worker_restart(
    a: argparse.Namespace,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    run: Callable[[list[str]], int] = _run_argv,
    platform: str = sys.platform,
) -> int:
    """Without `--when-idle` nothing is written. Otherwise this machine's host: drain, poll until no live lane is on it,
    restart `--unit`, activate. A timeout or a failed restart activates it again and exits 1, or 2 when that fails too
    and the host stays draining; a timeout restarts nothing."""
    if not a.when_idle:
        print("refused: a plain restart kills the worker's lanes and every phase it holds loses an attempt; "
              "pass --when-idle to drain first")
        return 1
    argv = worker_restart.restart_argv(platform, a.unit, os.getuid())
    if not argv:
        print(worker_restart.unsupported_line(platform))
        return 1
    _, runs_dir, rc = _leader_runs_dir_or_refuse(a)
    if rc is not None:
        return rc
    name = socket.gethostname()  # only this machine's service manager is reachable, so only this host can be restarted
    code = _set_state(a, name, "draining")
    if code != 0:
        return code
    print(worker_restart.step_line("drain", name, "draining, no new claims"))
    started = clock()
    while True:
        rows = run_store.hosts(runs_dir)
        remaining = worker_restart.claims_held(
            name, name, run_store.live_lanes(runs_dir, _now_iso()), next((r for r in rows if r.get("name") == name), None),
        )
        print(worker_restart.wait_line(name, remaining))
        decision = worker_restart.wait_decision(remaining, clock() - started, a.timeout)
        if decision != "wait":
            break
        sleep(worker_restart.POLL_S)
    failed = 0
    if decision == "give_up":
        print(worker_restart.timeout_line(name, remaining, a.timeout))
        failed = 1
    else:
        print(worker_restart.step_line("restart", name, " ".join(argv)))
        exit_code = run(argv)
        if exit_code != 0:
            print(worker_restart.step_line("restart", name, f"failed with exit {exit_code}"))
            failed = 1
    again = _activate_again(a, name)
    if again != 0:
        print(f"{name} is still draining: run `cox host activate {name}` once the store answers")
        return 2
    return failed
