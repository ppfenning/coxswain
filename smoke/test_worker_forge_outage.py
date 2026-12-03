"""A worker claims nothing while the forge is unreachable, and claims again once it answers.

The real `cox worker run` is started with its forge probe pointed (`COXSWAIN_FORGE_PROBE_REPO`) at a checkout whose
origin refuses connections. A ready phase must stay ready with no attempt spent and no claim_epoch moved over several
passes; then the origin is made reachable and the worker takes the phase to approval. A second case leaves the override
unset, so the probe runs against the queued phase's own checkout, the default an installed worker uses."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import time

import pytest

from smoke import plan
from smoke.conftest import TEAM

psycopg = pytest.importorskip("psycopg")

INITIATIVE, NOTE = "ship", plan.SMOKE_NOTE
PROBE_EVERY_S = "2"  # the worker's own re-probe interval here, so the smoke does not wait a minute for it


def _queued(launchable, sandbox) -> dict:
    """A phase initiative filed and one chair tick run: the first phase's row, as `cox worker status --json` reads it."""
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["policy"] = {"dispatch": {"lane_model": "phase", "lane_prereqs": False}}
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the note."))
    fields = {"id": "t1", "title": "Add the note", "state": "ready", "phase": "p1", "repo": "app"}
    sandbox.write(f"work/{INITIATIVE}/p1/t1.md", plan.work_item_text(fields, f"Add {NOTE} holding ok."))
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE]))
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    row = _row(sandbox)
    assert row is not None, tick.stdout + tick.stderr
    return row


def _row(sandbox) -> dict | None:
    done = sandbox.cox("worker", "status", "--json", cwd=sandbox.workspace)
    assert done.returncode == 0, done.stdout + done.stderr
    return next((r for r in json.loads(done.stdout)["phases"] if (r["initiative"], r["phase"]) == (INITIATIVE, "p1")), None)


def _until(check, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(1)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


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
    log = sandbox.home / "worker-forge.log"
    with open(log, "w", encoding="utf-8") as out:
        proc = subprocess.Popen([str(sandbox.install.cox), "worker", "run", "--name", "w1"], env=env,
                                cwd=sandbox.workspace, text=True, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
    try:
        said = lambda: log.read_text(encoding="utf-8")  # noqa: E731
        _until(lambda: "stops claiming, the forge is unreachable" in said(), 60, f"the worker to stop claiming:\n{said()}")
        for _ in range(4):  # a few passes, and two probe intervals
            time.sleep(2.5)
            row = _row(sandbox)
            assert (row["state"], row["attempts"], row["claim_epoch"]) == ("ready", 0, 0), (row, said())
        assert said().count("stops claiming") == 1, said()  # logged once, not once per pass
        assert proc.poll() is None, said()

        sandbox.git(probe_repo, "remote", "set-url", "origin", str(repo.origin))
        _until(lambda: "claims again, the forge answered" in said(), 60, f"the worker to claim again:\n{said()}")
        row = _until(lambda: (r := _row(sandbox)) and r["state"] == "finished" and r, 300, f"the phase to finish:\n{said()}")
        assert (row["outcome"], row["claim_epoch"], row["attempts"]) == ("approved", 1, 1), (row, said())
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)


def test_a_worker_with_no_probe_override_probes_the_checkout_its_launch_fetches_in(launchable, repo):
    """The default target, the one an installed worker uses: `COXSWAIN_FORGE_PROBE_REPO` is unset, so the probe lists the
    origin of the queued phase's own checkout (`~/src/app`), which here refuses connections."""
    sandbox = launchable.sandbox
    before = _queued(launchable, sandbox)
    assert (before["state"], before["claim_epoch"], before["attempts"]) == ("ready", 0, 0), before

    sandbox.git(repo.path, "remote", "set-url", "origin", _refused_url())
    env = {k: v for k, v in sandbox.env.items() if k != "COXSWAIN_FORGE_PROBE_REPO"}
    env["COXSWAIN_FORGE_PROBE_INTERVAL_S"] = PROBE_EVERY_S
    log = sandbox.home / "worker-forge-default.log"
    with open(log, "w", encoding="utf-8") as out:
        proc = subprocess.Popen([str(sandbox.install.cox), "worker", "run", "--name", "w1"], env=env,
                                cwd=sandbox.workspace, text=True, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
    try:
        said = lambda: log.read_text(encoding="utf-8")  # noqa: E731
        _until(lambda: "stops claiming, the forge is unreachable" in said(), 60, f"the worker to stop claiming:\n{said()}")
        for _ in range(3):
            time.sleep(2.5)
            row = _row(sandbox)
            assert (row["state"], row["attempts"], row["claim_epoch"]) == ("ready", 0, 0), (row, said())
        assert proc.poll() is None, said()
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)
