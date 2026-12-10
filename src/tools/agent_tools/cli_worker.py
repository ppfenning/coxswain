"""`cox worker restart`: drain this host, wait for its lanes to end, restart the worker, activate the host again."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable

from agent_tools import worker_restart
from agent_tools.cli_host import _host_store_write
from agent_tools.cli_lazy import host_cmd
from agent_tools.cli_runs import _leader_runs_dir_or_refuse
from agent_tools.cli_runs_fetch import _holder_label
from agent_tools.interrupt_signals import sigterm_as_interrupt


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
    """Without `--when-idle` nothing is written. Otherwise this machine's worker (NAME may be `local` or a worker registered
    by this machine, else refused with nothing written; its own hosts row must exist): drain that row, poll until the
    worker holds no lane and no unlaunched phase claim by the store's clock, restart `--unit` (default: the unit
    `cox worker service` writes), activate. An unreadable
    store never reads as idle. A timeout or a failed restart activates it again and exits 1, or 2 when that fails too
    and the host stays draining; a timeout restarts nothing. Once drained, SIGTERM and
    SIGHUP raise KeyboardInterrupt like Ctrl-C, so any of them during the wait or the restart activates it again before
    it propagates; the previous handlers are put back on the way out."""
    if not a.when_idle:
        print("refused: a plain restart kills the worker's lanes and every phase it holds loses an attempt; "
              "pass --when-idle to drain first")
        return 1
    if a.timeout < 0:
        print("refused: --timeout must be 0 or more seconds")
        return 1
    from agent_tools import worker_service  # heavy: kept off every other command's import path

    argv = worker_restart.restart_argv(platform, a.unit or worker_service.default_unit(platform), os.getuid())
    if not argv:
        print(worker_restart.unsupported_line(platform))
        return 1
    _, runs_dir, rc = _leader_runs_dir_or_refuse(a)
    if runs_dir is None or rc is not None:
        return 1 if rc is None else rc
    from agent_tools import worker_ports  # heavy: kept off every other command's import path
    from harness import worker_identity

    local = socket.gethostname()
    first = worker_ports.read_claims(runs_dir)
    name = worker_restart.restart_target(a.name, local, first, worker_identity.machine_id(runs_dir.parent))
    if name is None:
        print(worker_restart.mismatch_line(str(a.name), local))
        return 1
    if first is not None and worker_restart.claim_runs(name, local, first) is None:
        print(worker_restart.no_host_row_line(name))
        return 1
    restore_signals = sigterm_as_interrupt((signal.SIGTERM, signal.SIGHUP))  # before the drain write: no gap to strand the host in
    activated = False
    try:
        code = _set_state(a, name, "draining")
        if code != 0:
            activated = True  # the drain was refused, so there is nothing to undo
            return code
        print(worker_restart.step_line("drain", name, "draining, no new claims"))
        started = clock()
        while True:
            reading = worker_ports.read_claims(runs_dir)
            runs = worker_restart.claim_runs(name, local, reading)
            remaining = None if runs is None else len(runs)
            print(worker_restart.wait_line(name, remaining))
            decision = worker_restart.wait_decision(remaining, clock() - started, a.timeout)
            if decision != "wait":
                break
            sleep(worker_restart.POLL_S)
        restart_exit: int | None = None
        if decision == "give_up":
            print(worker_restart.timeout_line(name, remaining, a.timeout))
        else:
            print(worker_restart.step_line("restart", name, " ".join(argv)))
            restart_exit = run(argv)
            if restart_exit != 0:
                print(worker_restart.step_line("restart", name, f"failed with exit {restart_exit}"))
        again = _activate_again(a, name)
        activated = True  # only once the call has returned: an interrupt inside it still reaches the retry below
    finally:
        if not activated:  # Ctrl-C, SIGTERM or SIGHUP between drain and activate must not strand the host
            print(worker_restart.step_line("interrupted", name, "activating again"))
            _activate_again(a, name)
        restore_signals()
    if again != 0:
        print(f"{name} is still draining: run `cox host activate {name}` once the store answers")
    return worker_restart.exit_code(decision == "give_up", restart_exit, again)
