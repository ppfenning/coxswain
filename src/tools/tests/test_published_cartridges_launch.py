"""A worker's local launch builds with the snapshot the chair published last, in a directory of its own.

The fetch half only. The sqlite `board_store` double makes `uses_store` false, so `published_cartridges` and the
lane-worker launch that calls `_fetch_published_cartridges` are covered by smoke/test_worker_cartridge_snapshot.py:
its three `published_cartridges` cases (publish fails, no `cartridges` directory, publish succeeds) run on Postgres.
"""

from __future__ import annotations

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
    assert crl._published_snapshot_sha(runs, "w1", "epic") == new
    assert crl._fetch_published_cartridges(runs, new) is None
    built = cs.snapshot_dir(runs, new)
    assert cs.sha_of(cs.read_tree(built)) == new
    assert cs.read_tree(folder) == stale, "the workspace copy is neither read nor written"
    assert (runs / cs._FETCHED).read_text().strip() == new, "the beat reads this marker"


def test_a_chair_that_is_also_a_worker_builds_from_the_published_snapshot_and_keeps_its_unpublished_edit(workspace: Path) -> None:
    runs, folder = workspace / "runs", workspace / "cartridges"
    published = cs.publish(runs, folder)
    _write(folder, "team/cartridge.yaml", b"k: edited after the publish\n")  # the chair's edit, not yet queued
    edited = cs.read_tree(folder)
    assert crl._fetch_published_cartridges(runs, published) is None
    assert cs.read_tree(folder) == edited
    assert cs.read_tree(cs.snapshot_dir(runs, published))["team/cartridge.yaml"] == {"text": "k: v\n"}


def test_a_snapshot_the_store_does_not_hold_is_refused_and_writes_nothing(workspace: Path) -> None:
    runs = workspace / "runs"
    refusal = crl._fetch_published_cartridges(runs, "0" * 64)
    assert refusal is not None and "so the phase is not launched: LookupError" in refusal
    assert not cs.snapshot_dir(runs, "0" * 64).exists()


def test_a_worker_with_no_published_snapshot_builds_with_its_workspace_cartridges(workspace: Path) -> None:
    runs = workspace / "runs"
    assert crl._published_snapshot_sha(runs, "w1", "epic") is None


def test_only_a_phase_workers_epic_launch_builds_from_a_snapshot(workspace: Path) -> None:
    runs = workspace / "runs"
    cs.publish(runs, workspace / "cartridges")
    assert crl._published_snapshot_sha(runs, None, "epic") is None
    assert crl._published_snapshot_sha(runs, "w1", "decompose") is None
