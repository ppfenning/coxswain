"""A worker whose smoke lock is held with a waiter does not claim a phase of that repository, and claims another's.

The phase smoke runs `pytest smoke -m "not forge"` inside `harness.check_gate.repo_gate_lock` (phase_lane.py), the lock
whose waiters the marks count. Here the real `repo_gate_lock` is held on one temp repository by a helper process, a
second helper blocks on it and so leaves a live mark through `enter_wait`, and the real installed `cox worker once` runs
against the test's store with one queued phase in each of two repositories. The worker's claim goes through
`claimable_caps`, which reads the store, asks `gate_queue` and logs what it leaves out. A worker is killed once its
claim is seen: the lane it started is not what is under test. The names are placeholders.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

SEED = """
import json
from harness import store_phases as sp
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

conn = connect({url!r})
migrate(conn, "2026-12-01T00:00:00Z", default_modules())
changes = [{{"op": "insert", "initiative": name, "phase": "p1", "kind": "build", "repo": "~/src/" + name,
            "requires": ["repo:" + name], "band": 1, "seq": n}} for n, name in enumerate(("busy", "free"))]
sp.apply_changes(conn, changes, "chair")
conn.close()
print(json.dumps(None))
"""

ROWS = """
import json
from harness import store_phases as sp
from harness.store_dialect import connect

conn = connect({url!r})
print(json.dumps({{r["initiative"]: [r["state"], r["claimed_by"]] for r in sp.list_rows(conn)}}))
conn.close()
"""

QUEUE = """
import json
from pathlib import Path
from harness.check_gate import gate_queue

print(json.dumps(gate_queue(Path({path!r}))))
"""

HOLD = """
import sys
from pathlib import Path
from harness.check_gate import repo_gate_lock

with repo_gate_lock(Path(sys.argv[1])):
    print("held", flush=True)
    sys.stdin.readline()
"""


def _until(check, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(0.2)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def _clone(sandbox, tmp_path: Path, name: str) -> Path:
    """A clone at `~/src/<name>` of a bare origin, with one commit on main pushed."""
    origin, path = tmp_path / f"{name}-origin.git", sandbox.home / "src" / name
    for argv in (["git", "init", "--quiet", "--bare", str(origin)], ["git", "clone", "--quiet", str(origin), str(path)]):
        done = subprocess.run(argv, env=sandbox.env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stdout + done.stderr
    (path / "README.md").write_text(f"{name}\n", encoding="utf-8")
    sandbox.git(path, "add", "README.md")
    sandbox.git(path, "commit", "--quiet", "-m", "init")
    sandbox.git(path, "push", "--quiet", "origin", "main")
    sandbox.git(path, "remote", "set-head", "origin", "main")
    return path


class Proc:
    """A process in a group of its own with its output in a file, killed whole when the test is done."""

    def __init__(self, sandbox, argv: list[str], log: Path, *, stdin: bool = False) -> None:
        self.log = log
        with open(log, "w", encoding="utf-8") as out:
            self.proc = subprocess.Popen(
                argv, env=sandbox.env, cwd=sandbox.workspace, text=True, stdout=out, stderr=subprocess.STDOUT,
                stdin=subprocess.PIPE if stdin else None, start_new_session=True,
            )

    def said(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def kill(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(timeout=30)

    def release(self) -> None:
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            self.proc.stdin.close()


def _gate(sandbox, path: Path) -> list:
    return sandbox.python_json(QUEUE.format(path=str(path)))


def _rows(sandbox) -> dict:
    return sandbox.python_json(ROWS.format(url=sandbox.store_url))


def _worker(sandbox, name: str, tmp_path: Path) -> Proc:
    return Proc(sandbox, [str(sandbox.install.cox), "worker", "once", "--name", name], tmp_path / f"{name}.log")


def test_a_worker_with_a_held_smoke_lock_and_a_waiter_claims_no_phase_of_that_repo_while_another_repos_phase_is_claimed(
        launchable, repo, tmp_path):
    sandbox = launchable.sandbox
    busy, free = _clone(sandbox, tmp_path, "busy"), _clone(sandbox, tmp_path, "free")
    assert sandbox.cox("worker", "status", cwd=sandbox.workspace).returncode == 0  # the store, migrated
    sandbox.python_json(SEED.format(url=sandbox.store_url))

    procs: list[Proc] = []
    try:
        holder = Proc(sandbox, [str(sandbox.install.python), "-c", HOLD, str(busy)], tmp_path / "holder.log", stdin=True)
        procs.append(holder)
        _until(lambda: "held" in holder.said(), 60, "the helper to hold the smoke lock of the busy repository")
        waiter = Proc(sandbox, [str(sandbox.install.python), "-c", HOLD, str(busy)], tmp_path / "waiter.log", stdin=True)
        procs.append(waiter)
        _until(lambda: _gate(sandbox, busy) == [True, 1], 60, "one live waiter mark on the busy repository")
        assert _gate(sandbox, free) == [False, 0]

        first = _worker(sandbox, "host-a", tmp_path)
        procs.append(first)
        _until(lambda: "host-a claimed free/p1" in first.said(), 120, "host-a to claim the free repository's phase")
        said = first.said()
        assert "host-a does not claim repo:busy: its smoke lock is held with 1 waiting" in said, said
        assert "host-a claimed busy/p1" not in said, said
        assert _rows(sandbox)["busy"] == ["ready", ""], _rows(sandbox)
        first.kill()

        waiter.kill()  # its mark stays on disk, but no live process owns it: the lock is held and nobody waits
        assert _gate(sandbox, busy) == [True, 0]
        second = _worker(sandbox, "host-b", tmp_path)
        procs.append(second)
        _until(lambda: "host-b claimed busy/p1" in second.said(), 120, "host-b to claim the busy repository's phase")
        assert "does not claim" not in second.said(), second.said()
    finally:
        for proc in procs:
            proc.release()
            proc.kill()
