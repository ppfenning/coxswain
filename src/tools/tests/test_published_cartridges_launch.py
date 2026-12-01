"""A launch on a host publishes the chair's cartridges and plans a fetch of that sha, in git or out of it."""

from __future__ import annotations

import argparse
import shlex
from pathlib import Path

import pytest

from agent_tools import cartridge_snapshot as cs
from agent_tools import cli_route_launch as crl
from agent_tools import courier_bus, remote_launch, run_store
from agent_tools.lane_hosts import LaneHost

HOST = LaneHost(name="lane-a", ssh="lane-a.example", workspace_dir="/srv/ws")
RUN_ID = "run-1"


def _write(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from harness.store_dialect import connect
    from harness.store_migrate import default_modules, migrate

    conn = connect(f"sqlite:///{tmp_path / 'store.db'}")
    migrate(conn, "2026-11-12T00:00:00Z", default_modules())
    monkeypatch.setattr(cs, "_conn", lambda runs_dir: conn)
    monkeypatch.setattr(courier_bus, "uses_store", lambda path: True)
    monkeypatch.setattr(run_store, "hosts", lambda runs_dir: [])
    monkeypatch.setattr(crl, "_host_auth_output", lambda argv: "")
    ws = tmp_path / "ws"
    (ws / "runs").mkdir(parents=True)
    (ws / "work" / "init").mkdir(parents=True)
    _write(ws / "cartridges", "team/cartridge.yaml", b"k: v\n")
    _write(ws / "cartridges", "team/hooks/check.sh", b"#!/bin/sh\n")
    yield ws
    conn.close()


def _args(tmp_path: Path, ws: Path, git: bool) -> argparse.Namespace:
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"chair:\n  workspace_git: {'true' if git else 'false'}\n", encoding="utf-8")
    return argparse.Namespace(initiative=str(ws / "work" / "init"), profile=str(profile), label="test")


def _launch(a: argparse.Namespace, ws: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Runs `_route_launch_on_host` and returns the keywords it handed to `launch_on_host`."""
    seen: dict = {}

    def record(*args, **kwargs) -> dict:
        seen.update(kwargs)
        return {"host": HOST.name}

    monkeypatch.setattr(remote_launch, "launch_on_host", record)
    assert crl._route_launch_on_host(a, HOST, ws / "runs", RUN_ID) == 0
    return seen


def _plan(seen: dict) -> list[list[str]]:
    return remote_launch.launch_plan(
        HOST, "init", RUN_ID, "test", cartridges=seen["cartridges"], cartridge_sha=seen["cartridge_sha"],
    )


def _words(step: list[str]) -> list[str]:
    return [word for part in step for word in shlex.split(part)]


def _fetch_steps(plan: list[list[str]]) -> list[list[str]]:
    return [_words(s) for s in plan if "fetch" in _words(s) and "--sha" in _words(s)]


def _cartridge_rsyncs(plan: list[list[str]]) -> list[list[str]]:
    return [s for s in plan if s[0] == "rsync" and any(arg.startswith("cartridges/") for arg in s)]


@pytest.mark.parametrize("git", [True, False])
def test_a_launch_passes_the_published_sha_with_the_workspace_in_git_or_out(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch, git: bool) -> None:
    seen = _launch(_args(tmp_path, workspace, git), workspace, monkeypatch)
    assert seen["cartridge_sha"] == cs.sha_of(cs.read_tree(workspace / "cartridges"))
    assert seen["cartridges"] == "cartridges"


@pytest.mark.parametrize("git", [True, False])
def test_an_edited_cartridge_reaches_the_fetch_step_as_a_new_sha(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch, git: bool) -> None:
    a = _args(tmp_path, workspace, git)
    first = _launch(a, workspace, monkeypatch)
    _write(workspace / "cartridges", "team/cartridge.yaml", b"k: w\n")
    second = _launch(a, workspace, monkeypatch)
    assert second["cartridge_sha"] != first["cartridge_sha"]
    plan = _plan(second)
    fetches = _fetch_steps(plan)
    assert len(fetches) == 1 and second["cartridge_sha"] in fetches[0] and "--replace" in fetches[0]
    assert _cartridge_rsyncs(plan) == [], "the snapshot replaces the copy"


def test_a_publish_that_raises_keeps_the_copy_plan(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(cs, "publish", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("store down")))
    seen = _launch(_args(tmp_path, workspace, True), workspace, monkeypatch)
    assert seen["cartridge_sha"] is None
    assert "copying them instead" in capsys.readouterr().out
    plan = _plan(seen)
    assert _fetch_steps(plan) == []
    assert len(_cartridge_rsyncs(plan)) == 2, "the push and its check are back"


def test_a_stale_worker_with_a_local_edit_ends_equal_to_the_snapshot(tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _launch(_args(tmp_path, workspace, True), workspace, monkeypatch)
    (step,) = _fetch_steps(_plan(seen))
    sha = step[step.index("--sha") + 1]
    worker = tmp_path / "worker"
    _write(worker, "team/cartridge.yaml", b"k: old\n")
    _write(worker, "team/stale/left.md", b"stale\n")
    _write(worker, "team/hooks/check.sh", b"#!/bin/sh\necho mine\n")
    assert "--replace" in step
    cs.fetch(workspace / "runs", sha, worker, replace=True)
    assert cs.read_tree(worker) == cs.read_tree(workspace / "cartridges")
