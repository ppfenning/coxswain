"""A worker builds with the cartridge snapshot the chair published when it queued the phase, and `cox host list` shows the one it holds.

Real installed `cox` against the test's store. A chair tick queues a phase after a cartridge change and pins the
published digest on the phase's row. `cox worker once` claims the row and runs the lane-worker launch with that digest,
which writes it to `runs/cartridge-snapshots/<sha12>` and builds from there, whatever was published since. A row with no
sha falls back to the latest published snapshot and says so. `cox host beat` then records that snapshot, and the host list line must end with its short sha. A
snapshot the launch cannot write refuses the launch and leaves the claim for the next worker. `cox worker status` shows
the snapshot each worker's own launch built with, whatever the worker is named, and the doctor warns once the chair
publishes past it.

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

WORKER = "w-not-the-host"  # a worker's name need not be its machine's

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


PUBLISH = """import contextlib, io, json
from pathlib import Path
from agent_tools import cartridge_snapshot as cs
from agent_tools import cli_route_launch as crl

out = []
for runs in {runs!r}:
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        got = crl.published_cartridges(Path(runs))
    out.append([got, said.getvalue(), cs.latest_sha(Path(runs))])
print(json.dumps(out))
"""


def test_published_cartridges_on_the_shared_store_publishes_a_workspace_s_directory_and_nothing_else(sandbox):
    folder = sandbox.workspace / "cartridges"
    (folder / "team").mkdir(parents=True)
    (folder / "team" / "cartridge.yaml").write_text("k: v\n", encoding="utf-8")
    bare = sandbox.home / "bare" / "runs"  # a workspace with no cartridges directory
    bare.mkdir(parents=True)
    empty = sandbox.home / "empty" / "runs"  # a cartridges directory with no file: the publish raises on it
    empty.mkdir(parents=True)
    (empty.parent / "cartridges").mkdir()
    runs = [str(sandbox.workspace / "runs"), str(bare), str(empty)]
    (sha, said, latest), nothing, refused = sandbox.python_json(PUBLISH.format(runs=runs))
    assert sha == latest == _held(sandbox, folder)[1] and said == "", "the workspace's directory is published, silently"
    assert nothing == [None, "", sha], "no directory publishes nothing and says nothing"
    assert refused[0] is None and refused[2] == sha
    assert "cartridges: could not publish to the store, copying them instead: ValueError" in refused[1]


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
    handed = _launched_cartridges_dir(sandbox)
    assert handed == str(_snapshot_folder(sandbox, latest)), "the harness was handed the snapshot directory, not the workspace copy"


def _launched_cartridges_dir(sandbox):
    """The `cartridges_dir` the worker's own launch of ship/p1 handed the harness, as its `<run>.launched.json` recorded it."""
    records = sorted((sandbox.workspace / "runs").glob("ship.p1-*.launched.json"))
    assert len(records) == 1, records
    return json.loads(records[0].read_text(encoding="utf-8"))["cartridges_dir"]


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
    """Queue a phase after a cartridge change, run a stale-copy worker not named for this machine (`WORKER`), register
    and beat this machine's host row; (the sha the worker built with, the chair's cartridges folder)."""
    sandbox = launchable.sandbox
    name = socket.gethostname()
    _, built, folder = _queue_a_phase_after_a_cartridge_change(launchable)
    (folder / "team" / "cartridge.yaml").write_text("k: old\n", encoding="utf-8")  # the worker's copy, behind the chair's
    stale = _held(sandbox, folder)[1]
    assert stale != built
    _worker_once(sandbox, WORKER)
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
    assert line.endswith(f"account claude:default  cartridges {built[:12]}"), listed.stdout


def _profile_with(sandbox, text):
    """Append `text` to the sandbox's routing profile."""
    path = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def _lane_hosts_text(sandbox, name, account):
    return f"lane_hosts:\n  - name: {name}\n    ssh: {name}.invalid\n    workspace_dir: {sandbox.workspace}\n    account: {account}\n"


def test_the_host_list_shows_the_account_the_profile_names_for_each_listed_host(sandbox):
    here = socket.gethostname()
    for name in (here, "host-b"):
        added = sandbox.cox("host", "add", name, "--ssh", f"{name}.invalid", "--capacity", "1")
        assert added.returncode == 0, added.stdout + added.stderr
    _profile_with(sandbox, _lane_hosts_text(sandbox, "host-b", "claude:work"))
    listed = sandbox.cox("host", "list")
    assert listed.returncode == 0, listed.stdout + listed.stderr
    lines = {row.split()[0]: row for row in listed.stdout.splitlines() if row.strip()}
    assert "account claude:default  cartridges" in lines[here], listed.stdout
    assert "account claude:work  cartridges" in lines["host-b"], listed.stdout


def test_the_host_list_names_a_remote_host_the_profile_does_not_name_as_unknown(sandbox):
    added = sandbox.cox("host", "add", "host-b", "--ssh", "host-b.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr
    listed = sandbox.cox("host", "list")
    assert "account unknown  cartridges" in listed.stdout and "claude:default" not in listed.stdout, listed.stdout


def test_the_host_list_refuses_a_profile_whose_account_is_malformed(sandbox):
    added = sandbox.cox("host", "add", "host-b", "--ssh", "host-b.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr
    _profile_with(sandbox, _lane_hosts_text(sandbox, "host-b", "'bad key'"))
    listed = sandbox.cox("host", "list")
    assert listed.returncode != 0 and "lane_hosts[0] account" in listed.stdout + listed.stderr, listed.stdout + listed.stderr


def test_the_host_list_refuses_a_profile_whose_top_level_account_is_malformed(sandbox):
    added = sandbox.cox("host", "add", "host-b", "--ssh", "host-b.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr
    _profile_with(sandbox, "account: 'bad key'\n")
    listed = sandbox.cox("host", "list")
    assert listed.returncode != 0 and "must be provider:label" in listed.stdout + listed.stderr, listed.stdout + listed.stderr


def _doctor_row(sandbox):
    doctor = sandbox.cox("setup", "doctor", "--json", timeout=300)
    return next(r for r in json.loads(doctor.stdout)["rows"] if r["check"] == "lane host cartridges")


def test_worker_status_shows_the_snapshot_each_worker_s_own_launch_built_with(launchable, repo):
    sandbox = launchable.sandbox
    built, folder = _beat_after_a_stale_worker_built(launchable)
    idle = subprocess.run(  # a second worker on the same machine, with nothing left to claim
        [str(sandbox.install.cox), "worker", "once", "--name", "w-idle"], env=sandbox.env, cwd=sandbox.workspace,
        text=True, capture_output=True, timeout=300, check=False,
    )
    assert idle.returncode == 0, idle.stdout + idle.stderr

    status = sandbox.cox("worker", "status")
    assert status.returncode == 0, status.stdout + status.stderr
    lines = {row.split(":")[0]: row for row in status.stdout.splitlines() if row.startswith("worker ")}
    assert lines[f"worker {WORKER}"].endswith(f"cartridges {built[:12]}"), status.stdout
    assert "cartridges" not in lines["worker w-idle"], "the other worker on this machine has built with none"
    shown = json.loads(sandbox.cox("worker", "status", "--json").stdout)["workers"]
    assert {w["name"]: w["cartridge_sha"] for w in shown} == {WORKER: built, "w-idle": ""}

    row = _doctor_row(sandbox)
    assert "holds cartridges" not in row["detail"], "the host built with the chair's latest published cartridges"
    (folder / "team" / "cartridge.yaml").write_text("k: newer\n", encoding="utf-8")
    published = sandbox.cox("route", "cartridges", "publish", "--into", str(folder))
    assert published.returncode == 0, published.stdout + published.stderr
    newer = published.stdout.strip().splitlines()[-1]
    assert newer != built
    row = _doctor_row(sandbox)
    assert row["warn"] is True and f"{socket.gethostname()} holds cartridges {built[:12]}" in row["detail"], row
    assert newer[:12] in row["detail"], row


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
    assert line.endswith(f"account claude:default  cartridges {built[:12]}"), listed.stdout
    row = _doctor_row(sandbox)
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


def _tree(sandbox, name, text, base):
    """A copy of the cartridges folder `base` whose `team/cartridge.yaml` holds `text`."""
    root = sandbox.home / name
    shutil.copytree(base, root)
    (root / "team" / "cartridge.yaml").write_text(text, encoding="utf-8")
    return root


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
    later = sandbox.cox("route", "cartridges", "publish", "--into", str(elsewhere))
    assert later.returncode == 0, later.stdout + later.stderr
    published = later.stdout.strip().splitlines()[-1]
    assert _held(sandbox, folder)[0] == published != queued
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
