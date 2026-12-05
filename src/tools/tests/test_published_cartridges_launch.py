"""A worker's local launch builds with the snapshot the chair published last, in a directory of its own.

The sqlite `board_store` double makes `uses_store` false, so `published_cartridges` returns None here; the publish it
gates (`_publish_workspace_cartridges`) runs against that sqlite store for real. The lane-worker launch that calls
`_fetch_published_cartridges` and `_record_worker_cartridges` is covered on Postgres by
smoke/test_worker_cartridge_snapshot.py.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent_tools import cartridge_snapshot as cs
from agent_tools import cli_route_launch as crl

pytestmark = pytest.mark.usefixtures("board_store")  # the launches read the store's rows; sqlite is its double


def _write(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A workspace whose runs directory holds a real (sqlite) store, the test double for the shared one."""
    ws = tmp_path / "ws"
    (ws / "runs").mkdir(parents=True)
    _write(ws / "cartridges", "team/cartridge.yaml", b"k: v\n")
    return ws


def test_a_stale_worker_workspace_builds_from_the_snapshot_published_after_the_change(workspace: Path) -> None:
    runs, folder = workspace / "runs", workspace / "cartridges"
    _write(folder, "team/cartridge.yaml", b"k: new\n")
    _write(folder, "team/context/builders.md", b"new context\n")
    new = cs.publish(runs, folder)  # the chair's change, published when the phase is queued
    _write(folder, "team/cartridge.yaml", b"k: stale\n")  # the worker's own copy, behind the chair's
    (folder / "team" / "context" / "builders.md").unlink()
    stale = cs.read_tree(folder)
    assert crl._published_snapshot_sha(runs, "w1", "epic", new) == new
    assert crl._fetch_published_cartridges(runs, new) is None
    built = cs.snapshot_dir(runs, new)
    assert cs.sha_of(cs.read_tree(built)) == new
    assert cs.read_tree(folder) == stale, "the workspace copy is neither read nor written"
    assert (runs / cs._FETCHED).read_text().strip() == new, "the beat reads this marker"


def test_a_snapshot_the_store_does_not_hold_is_refused_and_writes_nothing(workspace: Path) -> None:
    runs = workspace / "runs"
    refusal = crl._fetch_published_cartridges(runs, "0" * 64)
    assert refusal is not None and "so the phase is not launched: LookupError" in refusal
    assert not cs.snapshot_dir(runs, "0" * 64).exists()


def test_only_a_phase_workers_epic_launch_builds_from_a_snapshot(workspace: Path) -> None:
    runs = workspace / "runs"
    cs.publish(runs, workspace / "cartridges")
    assert crl._published_snapshot_sha(runs, None, "epic", "pinned") is None
    assert crl._published_snapshot_sha(runs, "w1", "decompose", "pinned") is None


def test_the_pinned_sha_wins_over_a_later_publish_and_latest_is_used_only_without_one(
    workspace: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    runs, folder = workspace / "runs", workspace / "cartridges"
    queued = cs.publish(runs, folder)
    _write(folder, "team/cartridge.yaml", b"k: later\n")
    later = cs.publish(runs, folder)
    assert later != queued and cs.latest_sha(runs) == later
    assert crl._published_snapshot_sha(runs, "w1", "epic", queued) == queued
    assert capsys.readouterr().out == "", "a pinned sha falls back to nothing, so says nothing"
    for unpinned in (None, ""):
        assert crl._published_snapshot_sha(runs, "w1", "epic", unpinned) == later
        assert "queued without a snapshot sha" in capsys.readouterr().out


def test_publish_without_a_time_stamps_the_snapshot_to_the_microsecond(workspace: Path) -> None:
    runs = workspace / "runs"
    cs.publish(runs, workspace / "cartridges")
    stored = cs._conn(runs).query_one("SELECT at FROM cartridge_snapshots", ())
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", stored[0]), stored[0]


def test_publishing_a_then_b_then_a_with_the_real_clock_leaves_a_the_latest(workspace: Path) -> None:
    runs, folder = workspace / "runs", workspace / "cartridges"
    a = cs.publish(runs, folder)
    _write(folder, "team/cartridge.yaml", b"k: b\n")
    b = cs.publish(runs, folder)
    _write(folder, "team/cartridge.yaml", b"k: v\n")
    assert cs.publish(runs, folder) == a != b
    assert cs.latest_sha(runs) == a


def test_published_cartridges_publishes_nothing_where_the_store_is_not_shared_or_there_is_no_directory(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    assert crl.published_cartridges(workspace / "runs") is None  # a cartridges directory, on a store that is not shared
    bare = tmp_path / "bare"
    (bare / "runs").mkdir(parents=True)
    assert crl.published_cartridges(bare / "runs") is None
    assert capsys.readouterr().out == ""
    assert cs.latest_sha(workspace / "runs") is None


def test_publishing_a_directory_with_no_file_raises_value_error(workspace: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="holds no cartridge files"):
        cs.publish(workspace / "runs", empty)


def test_a_workspace_with_cartridges_publishes_them_and_returns_the_sha_it_stored(
    workspace: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    runs = workspace / "runs"
    got = crl._publish_workspace_cartridges(runs)
    assert got == cs.latest_sha(runs) == cs.sha_of(cs.read_tree(workspace / "cartridges"))
    assert capsys.readouterr().out == ""


def test_a_workspace_with_no_cartridges_directory_publishes_nothing_and_says_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    runs = tmp_path / "bare" / "runs"
    runs.mkdir(parents=True)
    assert crl._publish_workspace_cartridges(runs) is None
    assert capsys.readouterr().out == "" and cs.latest_sha(runs) is None


def test_a_publish_the_store_cannot_take_is_said_and_returns_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runs = tmp_path / "empty" / "runs"
    runs.mkdir(parents=True)
    (runs.parent / "cartridges").mkdir()  # a directory with no file: `publish` raises on it
    assert crl._publish_workspace_cartridges(runs) is None
    assert "cartridges: could not publish to the store, copying them instead: ValueError" in capsys.readouterr().out
    assert cs.latest_sha(runs) is None


def _register(runs: Path, name: str) -> None:
    from agent_tools import run_store
    from harness import store_phases
    from harness.store_dialect import connect

    conn = connect(run_store.store_url_for(runs))
    try:
        assert store_phases.register(conn, name, [], 1, "up", "v", {}, machine_id=f"m-{name}").ok
    finally:
        conn.close()


def test_each_worker_s_launch_records_the_snapshot_it_built_with_on_its_own_row(
    workspace: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_tools import worker_ports

    runs = workspace / "runs"
    first = cs.publish(runs, workspace / "cartridges")
    _write(workspace / "cartridges", "team/cartridge.yaml", b"k: second\n")
    second = cs.publish(runs, workspace / "cartridges")
    for name in ("w-a", "w-b"):  # two workers on one machine, neither named for it
        _register(runs, name)
    crl._record_worker_cartridges(runs, "w-a", first)
    crl._record_worker_cartridges(runs, "w-b", second)
    crl._record_worker_cartridges(runs, "w-gone", second)
    assert capsys.readouterr().out == f"cartridges: no worker w-gone is registered to record snapshot {second[:12]} on\n"
    workers, _ = worker_ports.read_workers(runs)
    assert {str(w["name"]): w["cartridge_sha"] for w in workers} == {"w-a": first, "w-b": second}
    _register(runs, "w-a")  # a re-registration keeps what the last launch recorded
    assert {str(w["name"]): w["cartridge_sha"] for w in worker_ports.read_workers(runs)[0]}["w-a"] == first
