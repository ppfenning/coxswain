"""`cox host list` shows the cartridge snapshot a worker holds.

A real installed `cox` against the test's store. The chair publishes a snapshot. This machine's worker directory is
fetched to it with --replace and `cox host beat` records it. The list line must end with the new short sha. The drift
warning is `cox setup doctor`'s `lane host cartridges` row, covered by smoke/test_cartridge_snapshot_visibility.py.
"""

import socket

import pytest

from smoke.test_chair_launch_queue import _cartridge, _file_phase_initiative, _launch_pass, _profile, _queue

pytest.importorskip("psycopg")

LATEST = """import json
from pathlib import Path
from agent_tools import cartridge_snapshot as cs
runs = Path({runs!r})
print(json.dumps([cs.latest_sha(runs), cs.sha_of(cs.read_tree(Path({chair!r})))]))
"""


def test_a_fetched_snapshot_is_shown_on_the_host_list_line(sandbox):
    name = socket.gethostname()
    held = sandbox.workspace / "cartridges"
    chair = sandbox.home / "chair-cartridges"
    (chair / "team").mkdir(parents=True)
    (chair / "team" / "cartridge.yaml").write_text("k: new\n", encoding="utf-8")

    published = sandbox.cox("route", "cartridges", "publish", "--into", str(chair))
    assert published.returncode == 0, published.stdout + published.stderr
    new = published.stdout.strip().splitlines()[-1]
    added = sandbox.cox("host", "add", name, "--ssh", "host-a.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr

    fetched = sandbox.cox("route", "cartridges", "fetch", "--sha", new, "--replace", "--into", str(held))
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    beat = sandbox.cox("host", "beat")
    assert beat.returncode == 0, beat.stdout + beat.stderr
    listed = sandbox.cox("host", "list")
    line = next(row for row in listed.stdout.splitlines() if row.startswith(name))
    assert line.endswith(f"cartridges {new[:12]}"), listed.stdout


def test_a_phase_queued_after_a_cartridge_change_reaches_a_worker_whose_copy_is_stale(launchable, tmp_path):
    """The launch worker's `queue_phases` publishes the chair's cartridges; a worker's fetch by that sha replaces its stale copy."""
    sandbox = launchable.sandbox
    chair, worker = sandbox.workspace / "cartridges", tmp_path / "worker-cartridges"
    for folder in (chair, worker):
        (folder / "team").mkdir(parents=True)
        (folder / "team" / "cartridge.yaml").write_text("k: old\n", encoding="utf-8")
    (chair / "team" / "cartridge.yaml").write_text("k: new\n", encoding="utf-8")  # the chair's change, before the queue
    (chair / "team" / "builders.md").write_text("new context for builders\n", encoding="utf-8")
    _cartridge(launchable, lane_model="phase", lane_prereqs=False)
    _queue(_profile(sandbox), "launch")
    _file_phase_initiative(sandbox, "a")
    done = _launch_pass(sandbox)
    assert "queue_phases done" in done.stdout, done.stdout + done.stderr

    published, held = sandbox.python_json(LATEST.format(runs=str(sandbox.workspace / "runs"), chair=str(chair)))
    assert published == held, "queueing the phase published the chair's changed cartridges"
    fetched = sandbox.cox("route", "cartridges", "fetch", "--sha", published, "--replace", "--into", str(worker))
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    assert (worker / "team" / "cartridge.yaml").read_text(encoding="utf-8") == "k: new\n"
    assert (worker / "team" / "builders.md").read_text(encoding="utf-8") == "new context for builders\n"
