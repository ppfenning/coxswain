"""A worker's local launch builds with the snapshot the chair published last, not its stale workspace cartridges."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_cli_launch_on import (  # noqa: F401  (the two underscore fixtures are autouse)
    _logged_in_host,
    _no_ccusage,
    _setup,
)

from agent_tools import cartridge_snapshot as cs
from agent_tools import chair_exec_act, courier_bus
from agent_tools import cli_route_launch as crl
from agent_tools.cli import main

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
    _write(folder, "team/cartridge.yaml", b"k: stale\n")  # the worker's own copy, behind the chair's
    (folder / "team" / "context" / "builders.md").unlink()
    assert cs.sha_of(cs.read_tree(folder)) != new
    crl._fetch_published_cartridges(runs)
    assert cs.sha_of(cs.read_tree(folder)) == new
    assert (runs / cs._FETCHED).read_text().strip() == new, "the beat reads this marker"


def test_a_worker_with_no_published_snapshot_keeps_its_workspace_cartridges(workspace: Path) -> None:
    before = cs.read_tree(workspace / "cartridges")
    crl._fetch_published_cartridges(workspace / "runs")
    assert cs.read_tree(workspace / "cartridges") == before


@pytest.fixture
def shared_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """sqlite stands in for the shared store, as `test_courier_bus` does: only the URL scheme test is answered."""
    monkeypatch.setattr(courier_bus, "uses_store", lambda path: True)


def _queue(runs: Path, changes: list[dict]) -> None:
    action = {"kind": "queue_phases", "changes": changes, "reason": "ready"}
    done = chair_exec_act._queue_phases(action, SimpleNamespace(runs_dir=runs))
    assert done["status"] == "done", done


def test_queueing_a_phase_publishes_the_chair_s_cartridges_and_queueing_nothing_publishes_nothing(
    workspace: Path, shared_store: None,
) -> None:
    runs = workspace / "runs"
    _queue(runs, [])
    assert cs.latest_sha(runs) is None
    _queue(runs, [{"op": "insert", "initiative": "ship", "phase": "p1", "requires": []}])
    assert cs.latest_sha(runs) == cs.sha_of(cs.read_tree(workspace / "cartridges"))


def _stale_after_publish(tmp_path: Path) -> tuple[list[str], Path, str]:
    """The chair's workspace of `_setup`, its cartridges published, then rewound to the stale copy a worker holds."""
    ws, _, argv = _setup(tmp_path)
    folder = ws / "cartridges"
    _write(folder, "team/cartridge.yaml", b"k: new\n")
    published = cs.publish(ws / "runs", folder)
    _write(folder, "team/cartridge.yaml", b"k: stale\n")
    assert main([*argv, "--local", "--no-claim", "--dry-run"]) == 0  # loads the initiative's rows, which a worker's view reads
    return argv, folder, published


def test_an_epic_launch_on_a_worker_ends_with_the_published_cartridges(tmp_path: Path) -> None:
    argv, folder, published = _stale_after_publish(tmp_path)
    assert main([*argv, "--local", "--no-claim", "--phase", "p1", "--lane-worker", "w1", "--claim-epoch", "4"]) == 0
    assert cs.sha_of(cs.read_tree(folder)) == published


def test_a_decompose_launch_leaves_the_workspace_cartridges_alone(tmp_path: Path) -> None:
    argv, folder, published = _stale_after_publish(tmp_path)
    value = lambda flag: argv[argv.index(flag) + 1]  # noqa: E731
    decompose = ["route", "launch", "decompose", "--profile", value("--profile"),
                 "--idea", "a small idea", "--initiative-id", "idea", "--local", "--no-claim"]
    before = cs.read_tree(folder)
    main(decompose)
    assert cs.read_tree(folder) == before and cs.sha_of(before) != published
