"""The `spawn` fixture's stop path (smoke/conftest.py): a stopped child and its own child are both gone afterwards.

The child is the install's interpreter, started in a session of its own. It starts a grandchild in the same group and
is then stopped with SIGSTOP (state `T`), which holds SIGTERM pending. Nothing is stubbed.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time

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
        time.sleep(0.05)


def _gone(pid: int) -> bool:
    state = _state(pid)
    return not state or state.startswith("Z")  # a zombie is dead, only not yet reaped by its parent


def test_stopping_a_stopped_child_takes_its_own_children_with_it(spawn, install):
    child = spawn([str(install.python), "-c", CHILD], env=install.env, cwd=install.root)
    grandchild = int(child.proc.stdout.readline())
    assert _state(grandchild), "the grandchild did not start"

    os.kill(child.proc.pid, signal.SIGSTOP)
    _until(lambda: _state(child.proc.pid).startswith("T"), "the child to stop")

    child.stop()

    assert child.proc.poll() is not None
    _until(lambda: _gone(grandchild), "the grandchild to be gone")
    child.stop()  # a second stop of a gone group is harmless
