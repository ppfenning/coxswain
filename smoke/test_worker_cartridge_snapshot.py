"""A worker builds with the cartridge snapshot the chair published when it queued the phase, and `cox host list` shows the one it holds.

Real installed `cox` against the test's store. A chair tick queues a phase after a cartridge change and pins the
published digest on the phase's row. `cox worker once` claims the row and runs the lane-worker launch with that digest,
which writes it to `runs/cartridge-snapshots/<sha12>` and builds from there, whatever was published since. A row with no
sha falls back to the latest published snapshot and says so. `cox host beat` then records that snapshot, and the host list line must end with its short sha. A
snapshot the launch cannot write refuses the launch and leaves the claim for the next worker. The status line and the
drift warning are covered by smoke/test_cartridge_snapshot_visibility.py.

The sandbox has one workspace, so the chair's and the worker's `cartridges` are the same folder: the test rewinds it to
the stale copy between the queue and the worker, as a worker's own checkout would be behind the chair's. The worker
never writes that folder, so the same workspace also keeps the chair's unpublished edit through a worker launch.
"""

import json
import shutil
import socket
import subprocess

import pytest

from smoke import plan
from smoke.conftest import TEAM

pytest.importorskip("psycopg")

HELD = """import json
from pathlib import Path
from agent_tools import cartridge_snapshot as cs
print(json.dumps([cs.latest_sha(Path({runs!r})), cs.sha_of(cs.read_tree(Path({folder!r})))]))
"""


def _held(sandbox, folder):
    """(the sha the store holds as latest, the sha of `folder`'s files)."""
    return sandbox.python_json(HELD.format(runs=str(sandbox.workspace / "runs"), folder=str(folder)))


def _queue_a_phase_after_a_cartridge_change(launchable):
    """Publish `k: old`, change the chair's copy, queue a phase; (the old sha, the sha the queue published, the folder).
    The chair's folder also holds the launchable cartridges, so the snapshot a worker builds from is a complete directory."""
    sandbox = launchable.sandbox
    folder = sandbox.workspace / "cartridges"
    shutil.copytree(launchable.cartridges, folder)
    (folder / "team").mkdir()
    (folder / "team" / "cartridge.yaml").write_text("k: old\n", encoding="utf-8")
    first = sandbox.cox("route", "cartridges", "publish", "--into", str(folder))
    assert first.returncode == 0, first.stdout + first.stderr
    before, stale = _held(sandbox, folder)
    assert before == stale == first.stdout.strip().splitlines()[-1]

    (folder / "team" / "cartridge.yaml").write_text("k: new\n", encoding="utf-8")  # the chair's change
    (folder / "team" / "builders.md").write_text("new context for builders\n", encoding="utf-8")
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["policy"] = {"dispatch": {"lane_model": "phase", "lane_prereqs": False}}
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(path, folder / TEAM / "cartridge.yaml")  # the chair's change, in the folder it publishes
    sandbox.write("work/ship/initiative.md", plan.work_item_text({"id": "ship", "title": "Ship", "repo": "~/src/app"}, "Ship."))
    task = {"id": "t1", "title": "Add the note", "state": "ready", "phase": "p1", "repo": "app"}
    sandbox.write("work/ship/p1/t1.md", plan.work_item_text(task, f"Add {plan.SMOKE_NOTE} holding ok."))
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(plan.SMOKE_NOTE, "ok"), [plan.SMOKE_NOTE]))
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0 and "waits for a phase worker" in tick.stdout, tick.stdout + tick.stderr

    after, held = _held(sandbox, folder)
    assert after != before and after == held, "queueing the phase published the chair's change"
    return before, after, folder


def _snapshot_folder(sandbox, sha):
    """The directory a worker's launch writes snapshot `sha` to."""
    return sandbox.workspace / "runs" / "cartridge-snapshots" / sha[:12]


def _a_stale_worker_runs_the_phase(sandbox, folder, latest):
    """Rewind the worker's copy to `k: old`, run `cox worker once`, check it claimed the phase and left the copy as it was."""
    (folder / "team" / "cartridge.yaml").write_text("k: old\n", encoding="utf-8")  # the worker's copy, behind the chair's
    (folder / "team" / "builders.md").unlink(missing_ok=True)
    stale = _held(sandbox, folder)[1]
    assert stale != latest
    _worker_once(sandbox)
    assert _held(sandbox, folder)[1] == stale, "the worker builds from its snapshot directory and does not write the workspace copy"
    handed = _launch_cartridges_dir(sandbox, latest)
    assert handed == str(_snapshot_folder(sandbox, latest)), "the harness is handed the snapshot directory, not the workspace copy"


def _cartridges_dir_of(output):
    """The directory after `--cartridges-dir` on the harness argv a dry-run launch prints; None when it prints none."""
    words = next((line.split() for line in output.splitlines() if line.startswith("dry-run: ") and " --cartridges-dir " in line), [])
    return words[words.index("--cartridges-dir") + 1] if words else None


def test_the_cartridges_dir_is_read_from_the_dry_run_harness_argv():
    line = "dry-run: /x/python /x/shell.py phase-lane --team t --cartridges-dir /w/runs/cartridge-snapshots/abc --run-id r"
    assert _cartridges_dir_of("cartridges: noted\n" + line + "\n") == "/w/runs/cartridge-snapshots/abc"
    assert _cartridges_dir_of("dry-run: would write initiative.md\n") is None


def _launch_cartridges_dir(sandbox, sha):
    """The `cartridges_dir` the harness argv carries for the launch `cox worker` runs for ship/p1 pinned to `sha`: the same
    `cox route launch epic --lane-worker ... --cartridge-sha` command (`worker.launch_argv`), with --dry-run, which prints
    the argv built from `launch_profile` and starts nothing."""
    dry = sandbox.cox(
        "route", "launch", "epic", "--local", "--initiative", "work/ship", "--phase", "p1", "--run-id", "dry-probe",
        "--label", "dry-probe", "--no-claim", "--lane-worker", "w1", "--claim-epoch", "1", "--cartridge-sha", sha, "--dry-run",
        cwd=sandbox.workspace,
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    found = _cartridges_dir_of(dry.stdout)
    assert found is not None, dry.stdout + dry.stderr
    return found


def _worker_once(sandbox, name="w1", must_exit_clean=True):
    """Run `cox worker once` as `name` in the sandbox workspace, check it claimed the phase; its output."""
    worker = subprocess.run(
        [str(sandbox.install.cox), "worker", "once", "--name", name], env=sandbox.env, cwd=sandbox.workspace,
        text=True, capture_output=True, timeout=300, check=False,
    )
    if must_exit_clean:
        assert worker.returncode == 0, worker.stdout + worker.stderr
    assert f"{name} claimed ship/p1" in worker.stdout + worker.stderr, worker.stdout + worker.stderr
    return worker.stdout + worker.stderr


def _beat_after_a_stale_worker_built(launchable):
    """Queue a phase after a cartridge change, run a stale-copy worker named for this machine, register and beat this
    machine's host row; (the sha the worker built with, the chair's cartridges folder). `cox worker status` joins a
    worker to its host row by name, so the worker takes the machine's name."""
    sandbox = launchable.sandbox
    name = socket.gethostname()
    _, built, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    (folder / "team" / "cartridge.yaml").write_text("k: old\n", encoding="utf-8")  # the worker's copy, behind the chair's
    stale = _held(sandbox, folder)[1]
    assert stale != built
    _worker_once(sandbox, name)
    assert _held(sandbox, _snapshot_folder(sandbox, built))[1] == built
    added = sandbox.cox("host", "add", name, "--ssh", "host-a.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr
    beat = sandbox.cox("host", "beat")
    assert beat.returncode == 0, beat.stdout + beat.stderr
    return built, folder


def test_a_worker_that_built_from_a_stale_copy_shows_the_snapshot_it_built_with_on_the_host_list_line(launchable, repo):
    built, _ = _beat_after_a_stale_worker_built(launchable)
    listed = launchable.sandbox.cox("host", "list")
    line = next(row for row in listed.stdout.splitlines() if row.startswith(socket.gethostname()))
    assert line.endswith(f"cartridges {built[:12]}"), listed.stdout


def test_a_remote_style_fetch_into_the_snapshot_directory_is_what_the_host_list_and_the_doctor_read(launchable, repo):
    sandbox = launchable.sandbox
    name = socket.gethostname()
    _, built, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    (folder / "team" / "cartridge.yaml").write_text("k: old\n", encoding="utf-8")  # the workspace copy stays stale
    fetched = sandbox.cox(  # the step `launch_plan` runs over ssh on a lane host: the snapshot directory, with the marker
        "route", "cartridges", "fetch", "--sha", built, "--into", str(_snapshot_folder(sandbox, built)), "--replace",
    )
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    added = sandbox.cox("host", "add", name, "--ssh", "host-a.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr
    beat = sandbox.cox("host", "beat")
    assert beat.returncode == 0, beat.stdout + beat.stderr
    listed = sandbox.cox("host", "list")
    line = next(row for row in listed.stdout.splitlines() if row.startswith(name))
    assert line.endswith(f"cartridges {built[:12]}"), listed.stdout
    doctor = sandbox.cox("setup", "doctor", "--json", timeout=300)
    row = next(r for r in json.loads(doctor.stdout)["rows"] if r["check"] == "lane host cartridges")
    assert f"{name} holds cartridges" not in row["detail"], row


def test_a_failed_snapshot_fetch_refuses_the_launch_and_leaves_the_claim_recoverable(launchable, repo):
    sandbox = launchable.sandbox
    _, queued, _ = _queue_a_phase_after_a_cartridge_change(launchable)
    obstruction = _snapshot_folder(sandbox, queued)
    obstruction.parent.mkdir(parents=True, exist_ok=True)
    obstruction.write_text("a file where the snapshot directory goes\n", encoding="utf-8")
    refused = _worker_once(sandbox, must_exit_clean=False)
    assert "could not fetch snapshot" in refused, refused
    assert obstruction.is_file(), "nothing was built into the snapshot directory"
    obstruction.unlink()
    _worker_once(sandbox)  # the claim was left recoverable: the next worker takes the phase and builds
    assert _held(sandbox, _snapshot_folder(sandbox, queued))[1] == queued


def test_a_lane_worker_launch_brings_a_stale_copy_to_the_snapshot_published_when_the_phase_was_queued(launchable, repo):
    _, after, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    _a_stale_worker_runs_the_phase(launchable.sandbox, folder, after)
    built = _snapshot_folder(launchable.sandbox, after)
    assert _held(launchable.sandbox, built)[1] == after
    assert (built / "team" / "builders.md").read_text(encoding="utf-8") == "new context for builders\n"


def test_a_worker_on_the_chairs_own_workspace_builds_with_the_published_snapshot_and_keeps_the_chairs_edit(launchable, repo):
    _, queued, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    sandbox = launchable.sandbox
    (folder / "team" / "cartridge.yaml").write_text("k: edited after the queue\n", encoding="utf-8")  # the chair's edit, unpublished
    assert _held(sandbox, folder)[1] != queued
    _worker_once(sandbox)  # the same workspace: the worker builds from the snapshot, never from this edit
    assert (folder / "team" / "cartridge.yaml").read_text(encoding="utf-8") == "k: edited after the queue\n"
    built = _snapshot_folder(sandbox, queued)
    assert _held(sandbox, built)[1] == queued
    assert (built / "team" / "cartridge.yaml").read_text(encoding="utf-8") == "k: new\n"


REPUBLISH = """import json
from pathlib import Path
from agent_tools import cartridge_snapshot as cs

runs = Path({runs!r})
shas = [cs.publish(runs, Path(root), at=at) for root, at in {steps!r}]
print(json.dumps([shas, cs.latest_sha(runs)]))
"""


def _publish_at(sandbox, steps):
    """Publish each (folder, time) in order on the shared store; (the shas published, the sha the store holds as latest)."""
    return sandbox.python_json(REPUBLISH.format(runs=str(sandbox.workspace / "runs"), steps=[(str(r), at) for r, at in steps]))


def _tree(sandbox, name, text, base=None):
    """A cartridges folder holding `team/cartridge.yaml` with `text`, over a copy of `base` when given."""
    root = sandbox.home / name
    if base is not None:
        shutil.copytree(base, root)
    (root / "team").mkdir(parents=True, exist_ok=True)
    (root / "team" / "cartridge.yaml").write_text(text, encoding="utf-8")
    return root


def test_publishing_a_then_b_then_a_leaves_a_the_latest_on_the_shared_store(sandbox):
    a = _tree(sandbox, "snap-a", "k: a\n")
    b = _tree(sandbox, "snap-b", "k: b\n")
    shas, latest = _publish_at(sandbox, [(a, "2026-12-01T00:00:01Z"), (b, "2026-12-01T00:00:02Z"), (a, "2026-12-01T00:00:03Z")])
    assert shas[0] == shas[2] != shas[1]
    assert latest == shas[0], "the chair reverted to A: A is what a worker fetches"


ROW_SHA = """import json
from pathlib import Path
from agent_tools import run_store
from harness import store_dialect, store_phases

conn = store_dialect.connect(run_store.store_url_for(Path({runs!r})))
try:
    {write}
    print(json.dumps(store_phases.get_row(conn, "ship", "p1")["cartridge_sha"]))
finally:
    conn.close()
"""


def _row_sha(sandbox, clear=False):
    """The `cartridge_sha` of the ship/p1 queue row; with `clear`, first blanked, as a row queued before the column was."""
    write = "pass" if not clear else "\n    with conn.transaction():\n        conn.execute(\"UPDATE phase_queue SET cartridge_sha = ''\")"
    return sandbox.python_json(ROW_SHA.format(runs=str(sandbox.workspace / "runs"), write=write))


def test_a_publish_after_the_queue_is_not_the_snapshot_the_worker_builds_with_it_builds_with_the_queued_one(launchable, repo):
    _, queued, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    sandbox = launchable.sandbox
    assert _row_sha(sandbox) == queued, "the queue pinned the snapshot it published on the phase's row"
    elsewhere = _tree(sandbox, "snap-elsewhere", "k: elsewhere\n", base=folder)
    (published,), latest = _publish_at(sandbox, [(elsewhere, "2999-01-01T00:00:00Z")])
    assert latest == published != queued
    _a_stale_worker_runs_the_phase(sandbox, folder, queued)
    built = _snapshot_folder(sandbox, queued)
    assert _held(sandbox, built)[1] == queued, "the sha is the one pinned when the phase was queued, not the latest at claim time"
    assert (built / "team" / "cartridge.yaml").read_text(encoding="utf-8") != "k: elsewhere\n"
    assert not _snapshot_folder(sandbox, published).exists(), "the later publish was never fetched"
    assert _row_sha(sandbox) == queued, "the claimed row still carries the queued sha"


FAIL_ROW = """import json
from pathlib import Path
from agent_tools import run_store
from harness import store_dialect

conn = store_dialect.connect(run_store.store_url_for(Path({runs!r})))
try:
    with conn.transaction():
        changed = conn.execute("UPDATE phase_queue SET state = 'finished', outcome = 'failed', attempts = 3, lease_until = ''")
    print(json.dumps(changed))
finally:
    conn.close()
"""


def test_a_phase_reopened_after_a_cartridge_change_builds_with_the_snapshot_published_since_its_first_queue(launchable, repo):
    _, first, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    sandbox = launchable.sandbox
    assert sandbox.python_json(FAIL_ROW.format(runs=str(sandbox.workspace / "runs"))) == 1  # the phase finished failed
    (folder / "team" / "cartridge.yaml").write_text("k: newer\n", encoding="utf-8")  # the chair's second change
    published = sandbox.cox("route", "cartridges", "publish", "--into", str(folder))
    assert published.returncode == 0, published.stdout + published.stderr
    second = published.stdout.strip().splitlines()[-1]
    assert second != first
    reopened = sandbox.cox("worker", "reopen", "ship/p1", "--reason", "cartridge changed", "--by", "smoke-op", cwd=sandbox.workspace)
    assert reopened.returncode == 0, reopened.stdout + reopened.stderr
    assert _row_sha(sandbox) == second, "the reopen pinned the snapshot published since the first queue"
    _a_stale_worker_runs_the_phase(sandbox, folder, second)  # the worker's copy is `k: old`
    built = _snapshot_folder(sandbox, second)
    assert _held(sandbox, built)[1] == second, "the launch's cartridges directory is the second snapshot's"
    assert (built / "team" / "cartridge.yaml").read_text(encoding="utf-8") == "k: newer\n"
    assert not _snapshot_folder(sandbox, first).exists(), "the first queue's snapshot was never fetched"


def test_a_phase_queued_without_a_sha_falls_back_to_the_latest_published_snapshot_and_says_so(launchable, repo):
    _, queued, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    sandbox = launchable.sandbox
    assert _row_sha(sandbox, clear=True) == "", "an older row carries no sha"
    _a_stale_worker_runs_the_phase(sandbox, folder, queued)
    assert _held(sandbox, _snapshot_folder(sandbox, queued))[1] == queued, "the latest published snapshot is what it built with"
    said = "".join(p.read_text(encoding="utf-8", errors="replace") for p in sandbox.workspace.rglob("*.out"))
    assert "queued without a snapshot sha" in said


PUBLISHED = """import contextlib, io, json
from pathlib import Path
from agent_tools import cartridge_snapshot as cs
from agent_tools import cli_route_launch

runs = Path({runs!r})
out = io.StringIO()
with contextlib.redirect_stdout(out):
    got = cli_route_launch.published_cartridges(runs)
print(json.dumps([got, out.getvalue(), cs.latest_sha(runs)]))
"""


def _published(sandbox):
    """(what `published_cartridges` returned, what it printed, the sha the store holds as latest), on the shared store."""
    return sandbox.python_json(PUBLISHED.format(runs=str(sandbox.workspace / "runs")))


def test_a_publish_the_store_cannot_take_is_said_and_returns_none(sandbox):
    (sandbox.workspace / "cartridges").mkdir()  # a directory with no file: `publish` raises on it
    got, printed, latest = _published(sandbox)
    assert got is None and latest is None
    assert "cartridges: could not publish to the store, copying them instead: ValueError" in printed


def test_a_workspace_with_no_cartridges_directory_publishes_nothing_and_says_nothing(sandbox):
    assert not (sandbox.workspace / "cartridges").exists()
    got, printed, latest = _published(sandbox)
    assert got is None and printed == "" and latest is None


def test_a_workspace_with_cartridges_on_the_shared_store_returns_the_sha_it_stored(sandbox):
    folder = sandbox.workspace / "cartridges"
    (folder / "team").mkdir(parents=True)
    (folder / "team" / "cartridge.yaml").write_text("k: v\n", encoding="utf-8")
    got, printed, latest = _published(sandbox)
    assert printed == ""
    assert got == latest == _held(sandbox, folder)[1]
