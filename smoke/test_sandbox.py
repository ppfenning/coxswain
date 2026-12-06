"""The `sandbox` fixture's stop path (smoke/conftest.py): what `Sandbox.spawn` started is gone after it, stopped or not.

The first child is the install's interpreter, which starts a grandchild in the same group and is then stopped with
SIGSTOP (state `T`), which holds SIGTERM pending. The second is the installed `cox worker run`, started through the
`Worker` the worker cases share, left running by a failed assertion. Nothing is stubbed.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time

import pytest

from smoke import plan
from smoke.test_worker_claims import Worker

CHILD = (
    "import subprocess, sys, time\n"
    "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
    "print(kid.pid, flush=True)\n"
    "time.sleep(600)\n"
)


def _state(pid: int) -> str:
    """The `ps` state of `pid`, empty when it is gone."""
    done = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=30, check=False)
    return done.stdout.strip()


def _until(done, what: str, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.2)  # each poll may run `ps` over the whole table


def _gone(pid: int) -> bool:
    state = _state(pid)
    return not state or state.startswith("Z")  # a zombie is dead, only not yet reaped by its parent


def _leaked(root) -> list[int]:
    """The guard's own reading of this machine's process table for `root`."""
    done = subprocess.run(["ps", "-eo", "pid=,stat=,command="], capture_output=True, text=True, timeout=30, check=True)
    return plan.leaked_worker_pids(done.stdout.splitlines(), str(root))


def test_stopping_a_stopped_child_takes_its_own_children_with_it(sandbox):
    child = sandbox.spawn([str(sandbox.install.python), "-c", CHILD], cwd=sandbox.install.root)
    grandchild = int(child.proc.stdout.readline())
    assert _state(grandchild), "the grandchild did not start"

    os.kill(child.proc.pid, signal.SIGSTOP)
    _until(lambda: _state(child.proc.pid).startswith("T"), "the child to stop")

    sandbox.stop_children()

    assert child.proc.poll() is not None
    _until(lambda: _gone(grandchild), "the grandchild to be gone")
    child.stop()  # a second stop of a gone group is harmless


# Seconds a loaded machine may take to start the installed `cox` and to stop it: the setup waits, not the case's point.
SETUP_S = 60


def _fail_while_running(worker: Worker) -> None:
    """The case's one deliberate failure: an assertion that fails because the worker is still there."""
    assert worker.proc.poll() is not None, "the case fails here, its worker still running"


def test_a_worker_run_left_by_a_failed_assertion_is_gone_after_the_stop_path(sandbox, tmp_path_factory):
    root = tmp_path_factory.getbasetemp()
    worker = Worker(sandbox, "run", "--name", "leak")
    # Setup, outside `pytest.raises`: a slow start fails with its own message, never as the deliberate failure.
    _until(lambda: worker.proc.poll() is None and worker.proc.pid in _leaked(root),
           f"the guard to see the running worker:\n{worker.said()}", SETUP_S)
    os.killpg(worker.proc.pid, signal.SIGSTOP)  # stopped (`Ts`), as the orphans were
    _until(lambda: _state(worker.proc.pid).startswith("T"), "the worker to stop", SETUP_S)

    with pytest.raises(AssertionError, match="its worker still running"):
        _fail_while_running(worker)
    assert worker.proc.poll() is None, worker.said()

    sandbox.stop_children()  # what the `sandbox` fixture's teardown runs

    assert worker.proc.poll() is not None
    _until(lambda: _gone(worker.proc.pid), "the worker to be gone", SETUP_S)
    assert worker.proc.pid not in _leaked(root)
