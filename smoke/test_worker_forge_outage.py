"""A worker claims nothing while the forge is unreachable, and claims again once it answers.

The real `cox worker run` is started with its forge probe pointed (`COXSWAIN_FORGE_PROBE_REPO`) at a checkout whose
origin refuses connections. A ready phase must stay ready with no attempt spent and no claim_epoch moved over several
passes; then the origin is made reachable and the worker takes the phase to approval. A second case leaves the override
unset, so the probe runs against the queued phase's own checkout, the default an installed worker uses."""

from __future__ import annotations

import socket
import time
from contextlib import contextmanager
from dataclasses import replace

import pytest

from smoke.test_worker_claims import Worker, _queued, _row, _until

psycopg = pytest.importorskip("psycopg")

PROBE_EVERY_S = "2"  # the worker's own re-probe interval here, so the smoke does not wait a minute for it
STOPPED = "stops claiming, the forge is unreachable"


@contextmanager
def _worker_run(sandbox, env: dict[str, str]):
    """`cox worker run --name w1` under `env`, once it has said it stopped claiming; killed on the way out."""
    worker = Worker(replace(sandbox, env=env), "run", "--name", "w1")
    try:
        _until(lambda: STOPPED in worker.said(), 60, f"the worker to stop claiming:\n{worker.said()}")
        yield worker
    finally:
        worker.kill()


def _assert_unclaimed(sandbox, worker: Worker, passes: int) -> None:
    """The phase stays ready, with no attempt spent and no claim_epoch moved, for `passes` passes of 2.5s."""
    for _ in range(passes):
        time.sleep(2.5)
        row = _row(sandbox)
        assert (row["state"], row["attempts"], row["claim_epoch"]) == ("ready", 0, 0), (row, worker.said())
    assert worker.proc.poll() is None, worker.said()


def _refused_url() -> str:
    """An http address on this machine that nothing listens on."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
    return f"http://127.0.0.1:{port}/origin.git"


def test_a_worker_claims_nothing_while_the_forge_is_unreachable_and_claims_again_when_it_answers(launchable, repo, tmp_path):
    sandbox = launchable.sandbox
    before = _queued(launchable, sandbox)
    assert (before["state"], before["claim_epoch"], before["attempts"]) == ("ready", 0, 0), before

    probe_repo = tmp_path / "probe-checkout"
    probe_repo.mkdir()
    sandbox.git(probe_repo, "init", "--quiet")
    sandbox.git(probe_repo, "remote", "add", "origin", _refused_url())
    env = {**sandbox.env, "COXSWAIN_FORGE_PROBE_REPO": str(probe_repo), "COXSWAIN_FORGE_PROBE_INTERVAL_S": PROBE_EVERY_S}
    with _worker_run(sandbox, env) as worker:
        _assert_unclaimed(sandbox, worker, 4)  # a few passes, and two probe intervals
        assert worker.said().count("stops claiming") == 1, worker.said()  # logged once, not once per pass

        sandbox.git(probe_repo, "remote", "set-url", "origin", str(repo.origin))
        _until(lambda: "claims again, the forge answered" in worker.said(), 60, f"the worker to claim again:\n{worker.said()}")
        row = _until(lambda: (r := _row(sandbox)) and r["state"] == "finished" and r, 300,
                     f"the phase to finish:\n{worker.said()}")
        assert (row["outcome"], row["claim_epoch"], row["attempts"]) == ("approved", 1, 1), (row, worker.said())


def test_a_worker_with_no_probe_override_probes_the_checkout_its_launch_fetches_in(launchable, repo):
    """The default target, the one an installed worker uses: `COXSWAIN_FORGE_PROBE_REPO` is unset, so the probe lists the
    origin of the queued phase's own checkout (`~/src/app`), which here refuses connections."""
    sandbox = launchable.sandbox
    before = _queued(launchable, sandbox)
    assert (before["state"], before["claim_epoch"], before["attempts"]) == ("ready", 0, 0), before

    sandbox.git(repo.path, "remote", "set-url", "origin", _refused_url())
    env = {k: v for k, v in sandbox.env.items() if k != "COXSWAIN_FORGE_PROBE_REPO"}
    env["COXSWAIN_FORGE_PROBE_INTERVAL_S"] = PROBE_EVERY_S
    with _worker_run(sandbox, env) as worker:
        _assert_unclaimed(sandbox, worker, 3)
