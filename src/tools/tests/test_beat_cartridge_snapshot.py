from __future__ import annotations

import json
from pathlib import Path

from agent_tools import cli_host, host_cmd
from agent_tools.cartridge_snapshot import (
    _FETCHED,
    entry,
    read_snapshot_record,
    read_tree,
    sha_of,
    snapshot_dir,
    snapshot_record,
)

HELD = {"a.md": entry(b"one", False)}
EDITED = {"a.md": entry(b"two", False)}


def _no_answer(argv: list[str]) -> tuple[int, str]:
    return 1, ""


def test_the_snapshot_record_follows_the_marker_and_the_directory():
    sha = sha_of(HELD)
    assert snapshot_record(sha + "\n", HELD) == {"fetched": sha, "on_disk": sha}
    assert snapshot_record(None, HELD) == {"fetched": None, "on_disk": sha}
    assert snapshot_record("\n", HELD) == {"fetched": None, "on_disk": sha}
    assert snapshot_record("abc", None) == {"fetched": "abc", "on_disk": None}
    assert snapshot_record(sha, EDITED) == {"fetched": sha, "on_disk": sha_of(EDITED)}


def _snapshot(runs: Path, files: dict[str, bytes]) -> str:
    """Write `files` as the snapshot directory a worker's launch fetch writes under `runs`; its sha."""
    stage = runs / "stage"
    stage.mkdir(parents=True)
    for name, data in files.items():
        (stage / name).write_bytes(data)
    sha = sha_of(read_tree(stage))
    final = snapshot_dir(runs, sha)
    final.parent.mkdir(parents=True, exist_ok=True)
    stage.rename(final)
    return sha


def test_a_missing_marker_or_directory_reads_without_raising(tmp_path):
    none = {"fetched": None, "on_disk": None, "local": None}
    assert read_snapshot_record(tmp_path / "runs") == none
    runs = tmp_path / "ws" / "runs"
    runs.mkdir(parents=True)
    (runs / _FETCHED).write_text("0123456789abcdef\n")
    assert read_snapshot_record(runs) == {**none, "fetched": "0123456789abcdef"}


def test_an_unreadable_marker_gives_no_fetched_sha(tmp_path):
    runs = tmp_path / "ws" / "runs"
    runs.mkdir(parents=True)
    (runs / _FETCHED).mkdir()
    assert read_snapshot_record(runs) == {"fetched": None, "on_disk": None, "local": None}


def test_the_record_reads_the_snapshot_directory_the_marker_names_not_the_workspace_copy(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    built = _snapshot(runs, {"a.md": b"new"})
    (runs / _FETCHED).write_text(built + "\n")
    workspace_copy = tmp_path / "cartridges"  # a stale copy beside the runs: reported as `local`, never as what was built with
    workspace_copy.mkdir()
    (workspace_copy / "a.md").write_text("old")
    local = sha_of(read_tree(workspace_copy))
    assert local != built
    assert read_snapshot_record(runs) == {"fetched": built, "on_disk": built, "local": local}


def test_a_remote_host_whose_fetch_filled_the_workspace_copy_reads_that_copy_as_what_it_built_with(tmp_path):
    runs = tmp_path / "ws" / "runs"
    runs.mkdir(parents=True)
    copy = tmp_path / "ws" / "cartridges"  # `cox route cartridges fetch --into <workspace>/cartridges`: no snapshot directory
    copy.mkdir()
    (copy / "a.md").write_text("new")
    held = sha_of(read_tree(copy))
    (runs / _FETCHED).write_text(held + "\n")
    assert read_snapshot_record(runs) == {"fetched": held, "on_disk": held, "local": held}


def test_an_edited_snapshot_directory_differs_from_the_sha_its_marker_names(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    built = _snapshot(runs, {"a.md": b"new"})
    (runs / _FETCHED).write_text(built + "\n")
    (snapshot_dir(runs, built) / "a.md").write_text("edited")
    record = read_snapshot_record(runs)
    assert record["fetched"] == built and record["on_disk"] != built


def test_the_beat_versions_report_the_snapshot_last_built_with(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    built = _snapshot(runs, {"a.md": b"new"})
    (runs / _FETCHED).write_text(built + "\n")
    versions = host_cmd.beat_versions(_no_answer, None, None, None, None, [], str(runs))
    assert versions["cartridge_snapshot"] == {"fetched": built, "on_disk": built, "local": None}
    assert {"checkouts", "repos", "host_facts"} <= set(versions)


def test_the_beat_entry_point_reports_the_snapshot_the_launch_built_with_not_the_workspace_copy(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "runs").mkdir(parents=True)
    built = _snapshot(workspace / "runs", {"a.md": b"new"})
    (workspace / "runs" / _FETCHED).write_text(built + "\n")
    root = workspace / "cartridges"  # the workspace's own stale copy
    root.mkdir()
    (root / "a.md").write_text("old")
    argv = cli_host._beat_argv({"workspace_dir": str(workspace)}, "lane-a", workspace / "runs")
    recorded = json.loads(argv[argv.index("--versions") + 1])["cartridge_snapshot"]
    assert recorded == {"fetched": built, "on_disk": built, "local": sha_of(read_tree(root))}
