from __future__ import annotations

import json
import shlex
from pathlib import Path

from agent_tools import cli_host, host_cmd, remote_launch
from agent_tools.cartridge_snapshot import _FETCHED, entry, read_snapshot_record, read_tree, sha_of, snapshot_record
from agent_tools.lane_hosts import LaneHost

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


def test_a_missing_directory_reads_without_raising(tmp_path):
    assert read_snapshot_record(tmp_path / "runs", tmp_path / "none") == {"fetched": None, "on_disk": None}


def test_an_unreadable_marker_gives_no_fetched_sha(tmp_path):
    (tmp_path / _FETCHED).mkdir()
    root = tmp_path / "cartridges"
    root.mkdir()
    (root / "a.md").write_text("one")
    record = read_snapshot_record(tmp_path, root)
    assert record["fetched"] is None and record["on_disk"] == sha_of(read_tree(root))


def test_the_beat_versions_hold_the_fetched_and_edited_shas_of_a_directory(tmp_path):
    runs, root = tmp_path / "runs", tmp_path / "cartridges"
    runs.mkdir()
    root.mkdir()
    (root / "a.md").write_text("one")
    fetched = sha_of(read_tree(root))
    (runs / _FETCHED).write_text(fetched + "\n")
    (root / "a.md").write_text("two")
    versions = host_cmd.beat_versions(_no_answer, None, None, None, None, [], str(runs), str(root))
    assert versions["cartridge_snapshot"] == {"fetched": fetched, "on_disk": sha_of(read_tree(root))}
    assert versions["cartridge_snapshot"]["on_disk"] != fetched
    assert {"checkouts", "repos", "host_facts"} <= set(versions)


def test_the_beat_entry_point_reports_the_directory_the_launch_fetch_writes_into(tmp_path):
    workspace = tmp_path / "ws"
    root = workspace / "cartridges"
    (workspace / "runs").mkdir(parents=True)
    root.mkdir()
    (root / "a.md").write_text("one")
    fetched = sha_of(read_tree(root))
    (workspace / "runs" / _FETCHED).write_text(fetched + "\n")
    (root / "a.md").write_text("edited")
    team = tmp_path / "team-cartridges"  # the team cartridge location: a different directory with other content
    team.mkdir()
    (team / "b.md").write_text("team")
    profile = {"workspace_dir": str(workspace), "cartridges_dir": str(team)}
    argv = cli_host._beat_argv(profile, "lane-a", workspace / "runs")
    recorded = json.loads(argv[argv.index("--versions") + 1])["cartridge_snapshot"]
    plan = remote_launch.launch_plan(
        LaneHost(name="lane-a", ssh="lane-a.example", workspace_dir=str(workspace)), "init", "run-1", "test",
        cartridges="cartridges", cartridge_sha=fetched,
    )
    words = [w for step in plan for part in step for w in shlex.split(part)]
    into = Path(words[words.index("--into") + 1])
    assert into == root
    assert recorded == {"fetched": fetched, "on_disk": sha_of(read_tree(into))}
    assert recorded["on_disk"] != fetched
