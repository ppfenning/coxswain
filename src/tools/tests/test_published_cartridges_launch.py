"""A worker's local launch builds with the snapshot the chair published last, not its stale workspace cartridges.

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


def test_a_stale_worker_workspace_ends_with_the_snapshot_published_after_the_change(workspace: Path) -> None:
    runs, folder = workspace / "runs", workspace / "cartridges"
    _write(folder, "team/cartridge.yaml", b"k: new\n")
    _write(folder, "team/context/builders.md", b"new context\n")
    new = cs.publish(runs, folder)  # the chair's change, published when the phase is queued
    (runs / cs._PUBLISHED).unlink()  # this workspace stands for a worker's, which never published
    _write(folder, "team/cartridge.yaml", b"k: stale\n")  # the worker's own copy, behind the chair's
    (folder / "team" / "context" / "builders.md").unlink()
    assert cs.sha_of(cs.read_tree(folder)) != new
    crl._fetch_published_cartridges(runs)
    assert cs.sha_of(cs.read_tree(folder)) == new
    assert (runs / cs._FETCHED).read_text().strip() == new, "the beat reads this marker"


def test_a_workspace_that_published_keeps_its_own_cartridges_and_says_so(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runs, folder = workspace / "runs", workspace / "cartridges"
    published = cs.publish(runs, folder)
    _write(folder, "team/cartridge.yaml", b"k: edited after the publish\n")  # the chair's edit, not yet queued
    edited = cs.read_tree(folder)
    capsys.readouterr()
    crl._fetch_published_cartridges(runs)
    assert cs.read_tree(folder) == edited
    assert capsys.readouterr().out == "cartridges: this workspace publishes them; building with its own copy\n"
    assert (runs / cs._PUBLISHED).read_text().strip() == published


def test_a_worker_with_no_published_snapshot_keeps_its_workspace_cartridges(workspace: Path) -> None:
    from harness import store_cartridges

    runs = workspace / "runs"
    before = cs.read_tree(workspace / "cartridges")
    assert store_cartridges.latest(cs._conn(runs)) is None, "the store answered: nothing is published"
    assert cs.latest_sha(runs) is None
    crl._fetch_published_cartridges(runs)
    assert cs.read_tree(workspace / "cartridges") == before
