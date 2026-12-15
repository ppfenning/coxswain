"""A worker claims nothing while the forge is unreachable, and claims again once it answers.

The real `cox worker run` probes the origin of the queued phase's own checkout, the one its launch fetches in. The
origin is first set to a port that refuses connections: the ready phase must stay ready with no attempt spent and no
claim_epoch moved, polled every second for longer than one probe interval, so at least one re-probe has failed and the
"stops claiming" line is still the only one. The origin is then made reachable. Until the worker logs that it claims
again, every poll must still find the phase unclaimed; after it, the phase goes to approval. Each wait polls under a deadline."""

from __future__ import annotations

import socket
import time
from contextlib import contextmanager

import pytest

from agent_tools.forge_probe import INTERVAL_S
from smoke.test_worker_claims import Worker, _queued, _row, _until

psycopg = pytest.importorskip("psycopg")

STOPPED = "stops claiming, the forge is unreachable"
RESUMED = "claims again, the forge answered"
REPROBE_S = 2 * INTERVAL_S  # above the worker's probe interval, so the next probe has run


@contextmanager
def _worker_run(sandbox):
    """`cox worker run --name w1`, once it has said it stopped claiming; killed on the way out."""
    worker = Worker(sandbox, "run", "--name", "w1")
    try:
        _until(lambda: STOPPED in worker.said(), 60, f"the worker to stop claiming:\n{worker.said()}")
        yield worker
    finally:
        worker.kill()


def _refused_url() -> str:
    """An http address on this machine that nothing listens on."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
    return f"http://127.0.0.1:{port}/origin.git"


def _assert_unclaimed(sandbox, worker: Worker) -> None:
    row = _row(sandbox)
    assert (row["state"], row["attempts"], row["claim_epoch"]) == ("ready", 0, 0), (row, worker.said())
    assert worker.proc.poll() is None, worker.said()


def _unclaimed_for(sandbox, worker: Worker, seconds: float) -> None:
    """Every poll for `seconds` finds the phase ready, no attempt spent, no claim_epoch moved, the worker alive."""
    end = time.monotonic() + seconds

    def poll() -> bool:
        _assert_unclaimed(sandbox, worker)
        return time.monotonic() >= end

    _until(poll, seconds + 30, "the observation window to end")


def test_a_worker_claims_nothing_while_the_forge_is_unreachable_and_claims_again_when_it_answers(launchable, repo):
    sandbox = launchable.sandbox
    before = _queued(launchable, sandbox)
    assert (before["state"], before["claim_epoch"], before["attempts"]) == ("ready", 0, 0), before

    sandbox.git(repo.path, "remote", "set-url", "origin", _refused_url())
    with _worker_run(sandbox) as worker:
        _unclaimed_for(sandbox, worker, INTERVAL_S + 5)  # past one re-probe, which fails again
        assert worker.said().count("stops claiming") == 1, worker.said()  # once per state change, not once per probe
        assert RESUMED not in worker.said(), worker.said()

        sandbox.git(repo.path, "remote", "set-url", "origin", str(repo.origin))

        def resumed() -> bool:
            row = _row(sandbox)  # read before the log: no RESUMED yet means the row was read before any claim
            if RESUMED in worker.said():
                return True
            assert (row["state"], row["attempts"], row["claim_epoch"]) == ("ready", 0, 0), (row, worker.said())
            return False

        _until(resumed, REPROBE_S, f"the worker to claim again:\n{worker.said()}")
        row = _until(lambda: (r := _row(sandbox)) and r["state"] == "finished" and r, 300,
                     f"the phase to finish:\n{worker.said()}")
        assert (row["outcome"], row["claim_epoch"], row["attempts"]) == ("approved", 1, 1), (row, worker.said())
        assert worker.said().count("stops claiming") == 1 and worker.said().count(RESUMED) == 1, worker.said()
