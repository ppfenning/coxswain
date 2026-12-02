"""A launch plan fetches the sha of the chair's latest published cartridges, not a copy of the workspace's."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from agent_tools import cartridge_snapshot as cs
from agent_tools import cli_route_launch as crl
from agent_tools import remote_launch
from agent_tools.lane_hosts import LaneHost

HOST = LaneHost(name="lane-a", ssh="lane-a.example", workspace_dir="/srv/ws")


def _write(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A chair workspace whose runs directory holds a real (sqlite) store, the test double for the shared one."""
    ws = tmp_path / "ws"
    (ws / "runs").mkdir(parents=True)
    _write(ws / "cartridges", "team/cartridge.yaml", b"k: v\n")
    _write(ws / "cartridges", "team/hooks/check.sh", b"#!/bin/sh\n")
    return ws


def _plan(sha: str | None) -> list[list[str]]:
    return remote_launch.launch_plan(HOST, "init", "run-1", "test", cartridges="cartridges", cartridge_sha=sha)


def _words(step: list[str]) -> list[str]:
    return [word for part in step for word in shlex.split(part)]


def _fetch_steps(plan: list[list[str]]) -> list[list[str]]:
    return [_words(s) for s in plan if "fetch" in _words(s) and "--sha" in _words(s)]


def _cartridge_rsyncs(plan: list[list[str]]) -> list[list[str]]:
    return [s for s in plan if s[0] == "rsync" and any(arg.startswith("cartridges/") for arg in s)]


def test_a_cartridge_edit_after_a_publish_reaches_the_fetch_step_as_the_new_sha(workspace: Path) -> None:
    runs, folder = workspace / "runs", workspace / "cartridges"
    old = cs.publish(runs, folder)
    _write(folder, "team/cartridge.yaml", b"k: w\n")
    new = cs.publish(runs, folder)
    assert new != old
    held, fresh = _plan(old), _plan(new)
    assert [s[s.index("--sha") + 1] for s in _fetch_steps(held)] == [old]
    fetches = _fetch_steps(fresh)
    assert [s[s.index("--sha") + 1] for s in fetches] == [new] and "--replace" in fetches[0]
    assert _cartridge_rsyncs(fresh) == [], "the snapshot replaces the copy"


def test_a_workspace_without_a_shared_store_keeps_the_copy_plan(workspace: Path) -> None:
    assert crl._published_cartridges(workspace / "runs") is None
    plan = _plan(None)
    assert _fetch_steps(plan) == []
    assert len(_cartridge_rsyncs(plan)) == 2, "the push and its check are back"
