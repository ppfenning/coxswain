"""The `sandbox` fixture's stop path (smoke/conftest.py): what `Sandbox.spawn` started is gone after it, stopped or not.
And the session-start reaper: a new session removes a worker another lane run orphaned, and leaves a live one alone.

The first child is the install's interpreter, which starts a grandchild in the same group and is then stopped with
SIGSTOP (state `T`), which holds SIGTERM pending. The second is the installed `cox worker run`, started through the
`Worker` the worker cases share and stopped with SIGSTOP. Nothing is stubbed.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from harness.lane_pytest_tmp import lane_scratch_dir, run_scratch_root
from smoke import plan
from smoke.conftest import ROOT, _process_table, lane_layout, lane_temp_root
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


SLEEP = ["sleep", "600"]


def test_a_second_stop_does_not_signal_a_pgid_another_process_may_hold_now(sandbox):
    stopped = sandbox.spawn(SLEEP)
    bystander = sandbox.spawn(SLEEP)
    stopped.stop()
    stopped.pgid = bystander.pgid  # the pid the kernel reused, as far as the second stop can tell

    stopped.stop()

    assert stopped.stopped
    assert bystander.proc.poll() is None


def test_one_child_failing_to_stop_leaves_no_later_child_running(sandbox):
    survivor = sandbox.spawn(SLEEP)
    failing = sandbox.spawn(SLEEP)  # popped first
    real_pgid, failing.pgid = failing.pgid, 2**70  # `os.killpg` raises OverflowError, which is not suppressed
    try:
        with pytest.raises(OverflowError):
            sandbox.stop_children()
    finally:
        failing.pgid = real_pgid
        failing.stopped = False
        failing.stop()

    assert survivor.proc.poll() is not None
    assert not sandbox.children


# Seconds a loaded machine may take to start the installed `cox` and to stop it: the setup waits, not the case's point.
SETUP_S = 60


def test_a_stopped_worker_run_is_gone_after_stop_children(sandbox, tmp_path_factory):
    root = tmp_path_factory.getbasetemp()
    worker = Worker(sandbox, "run", "--name", "leak")
    _until(lambda: worker.proc.poll() is None and worker.proc.pid in plan.leaked_worker_pids(_process_table(), str(root)),
           f"the guard to see the running worker:\n{worker.said()}", SETUP_S)
    os.killpg(worker.proc.pid, signal.SIGSTOP)  # stopped (`Ts`), as the orphans were
    _until(lambda: _state(worker.proc.pid).startswith("T"), "the worker to stop", SETUP_S)

    sandbox.stop_children()

    assert worker.proc.poll() is not None
    _until(lambda: _gone(worker.proc.pid), "the worker to be gone", SETUP_S)
    assert worker.proc.pid not in plan.leaked_worker_pids(_process_table(), str(root))


# Starts argv in a session of its own and exits at once, so the child's parent becomes pid 1 or a subreaper.
ORPHAN = ("import subprocess, sys; print(subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL, stdout=open(sys.argv[1], 'w'), "
          "stderr=subprocess.STDOUT, start_new_session=True).pid)")


def test_a_new_session_reaps_a_worker_another_lane_run_orphaned_and_spares_a_live_one(sandbox, tmp_path):
    temp_root = lane_temp_root(Path(tempfile.gettempdir()).resolve())
    user = getpass.getuser()
    run = run_scratch_root(temp_root, tmp_path)  # another run's lane root beside this one's, under the shared temp root
    install = lane_scratch_dir(run, "smoke", "reaper") / f"pytest-of-{user}" / "pytest-0" / "install0"
    install.parent.mkdir(parents=True)
    install.symlink_to(sandbox.install.root)
    live = Worker(sandbox, "run", "--name", "live")
    try:
        started = subprocess.run(
            [sys.executable, "-c", ORPHAN, str(tmp_path / "orphan.log"), str(install / ".venv" / "bin" / "cox"), "worker",
             "run", "--name", "orphan"], env=sandbox.env, cwd=sandbox.workspace, capture_output=True, text=True,
            timeout=60, check=True,
        )
        orphan = int(started.stdout)
        _until(lambda: orphan in plan.orphan_worker_pids(_process_table(), str(temp_root), user, *lane_layout()),
               "the orphan to be seen as one", SETUP_S)
        os.kill(orphan, signal.SIGSTOP)  # stopped (`Ts`), as the orphans were
        _until(lambda: _state(orphan).startswith("T"), "the orphan to stop", SETUP_S)
        _until(lambda: live.proc.pid in plan.leaked_worker_pids(_process_table(), str(sandbox.install.root)),
               f"the live worker to run:\n{live.said()}", SETUP_S)

        # A new session: collect nothing, so only its session-start reaper and session-end guard act.
        new = subprocess.run([sys.executable, "-m", "pytest", "-q", "--co", "-p", "no:cacheprovider",
                              "smoke/test_sandbox.py", "-k", "no_case_has_this_name"],
                             cwd=ROOT, capture_output=True, text=True, timeout=300, check=False)

        assert f"pid {orphan}" in new.stderr, new.stdout + new.stderr
        _until(lambda: _gone(orphan), "the orphan to be gone", SETUP_S)
        assert live.proc.poll() is None, new.stderr  # a live session's worker is never reaped
        assert f"pid {live.proc.pid}" not in new.stderr
    finally:
        for pid in plan.leaked_worker_pids(_process_table(), str(run)):  # whatever this case started there, if it failed
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        install.unlink()
        shutil.rmtree(run)
