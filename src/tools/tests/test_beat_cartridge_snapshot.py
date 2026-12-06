from __future__ import annotations

import json
from pathlib import Path

from agent_tools import cli_host
from agent_tools.cartridge_snapshot import (
    _FETCHED,
    read_snapshot_record,
    read_tree,
    sha_of,
    snapshot_dir,
)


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
    none = {"on_disk": None, "local": None}
    assert read_snapshot_record(tmp_path / "runs") == none
    runs = tmp_path / "ws" / "runs"
    runs.mkdir(parents=True)
    (runs / _FETCHED).write_text("0123456789abcdef\n")
    assert read_snapshot_record(runs) == none


def test_an_unreadable_marker_gives_no_snapshot_sha(tmp_path):
    runs = tmp_path / "ws" / "runs"
    runs.mkdir(parents=True)
    (runs / _FETCHED).mkdir()
    assert read_snapshot_record(runs) == {"on_disk": None, "local": None}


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
    assert read_snapshot_record(runs) == {"on_disk": built, "local": local}


def test_an_edited_snapshot_directory_differs_from_the_sha_its_marker_names(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    built = _snapshot(runs, {"a.md": b"new"})
    (runs / _FETCHED).write_text(built + "\n")
    (snapshot_dir(runs, built) / "a.md").write_text("edited")
    record = read_snapshot_record(runs)
    assert record["on_disk"] != built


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
    assert recorded == {"on_disk": built, "local": sha_of(read_tree(root))}
