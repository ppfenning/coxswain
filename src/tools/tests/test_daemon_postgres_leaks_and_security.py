"""Focused regression tests for PR 1 (`fix/daemon-postgres-leaks-and-security`)."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_tools import (
    cartridge_snapshot,
    chair,
    chair_actions_cache,
    chair_land_sink,
    chair_queue,
    chair_read_cache,
    chair_read_idle_lands,
    chair_run,
    chair_service_host,
    chair_smoke,
    chair_tick_cache,
    cli,
    cli_chair,
    cli_chair_service,
    cli_route_launch,
    courier,
    courier_bus,
    file_modes,
    lander,
    lander_cli,
    lander_ports,
    mcp_ports,
    run_store,
    worker,
    worker_ports,
)
from agent_tools.chair_land_proc import LandSpec, encode_spec, land_key, paths_for
from agent_tools.chair_run import WorkerLands, _gather_bounded, run
from agent_tools.ci_gate import CiGate
from harness import phase_pick, store_notify
from harness.extras_tests import linux_only
from harness.store_phases import Claim


def test_bug_026_chair_worker_passes_listen_false_and_never_opens_store_nap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-026: `_chair_worker` uses `chair_queue.store_waiter` and must not leak a second listener via `_chair_run_deps`."""
    ws = tmp_path / "ws"
    runs = ws / "runs"
    runs.mkdir(parents=True)
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(f"workspace_dir: {ws}\n", encoding="utf-8")

    listen_calls: list[str] = []
    seen_listen_flags: list[bool] = []

    monkeypatch.setattr(store_notify, "listen", lambda url: listen_calls.append(url) or None)
    monkeypatch.setattr(cli_chair_service, "_leader_runs_dir_or_refuse", lambda _a: ({"workspace_dir": str(ws)}, runs, None))
    monkeypatch.setattr(cli_chair_service, "_lake_provider", lambda _a: ({"storage_url": "postgresql://u:p@h/db"}, ""))
    monkeypatch.setattr(run_store, "store_url_for", lambda _r: "postgresql://u:p@h/db")

    real_deps = cli_chair._chair_run_deps

    def spy_deps(*args, **kwargs):
        seen_listen_flags.append(kwargs.get("listen", True))
        deps = real_deps(*args, **kwargs)
        assert deps.wait is not None
        return deps

    monkeypatch.setattr(cli_chair_service, "_chair_run_deps", spy_deps)
    monkeypatch.setattr(cli_chair_service, "_chair_unwired_sources", lambda _deps: [])
    monkeypatch.setattr(chair_queue, "store_waiter", lambda _url, _sleep: (lambda _s: frozenset(), lambda: None))
    monkeypatch.setattr(chair_queue, "run", lambda *_a, **_k: 0)
    monkeypatch.setattr(cli_chair_service, "_worker_chores", lambda *_a, **_k: None)

    args = argparse.Namespace(
        kind="housekeeping",
        dry_run=False,
        poll=None,
        min_gap=30.0,
        settle=30.0,
        pass_deadline=None,
        once=True,
        profile=str(profile_path),
        label="w-test",
    )
    rc = cli_chair_service._chair_worker(args)
    assert rc == 0
    assert seen_listen_flags == [False]
    assert listen_calls == []


def test_bug_116_store_nap_reconnects_after_wait_error_and_closes_on_teardown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-116: `_store_nap` lazily opens, closes/reconnects on wait error, and `chair_run.run` closes it on exit."""
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(run_store, "store_url_for", lambda _r: "postgresql://u:p@127.0.0.1/db")
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    listeners: list[SimpleNamespace] = []
    attempt = [0]

    def fake_listen(_url: str):
        attempt[0] += 1
        idx = attempt[0]
        closed = [False]

        def wait(_sec: float) -> frozenset[str]:
            if idx == 1:
                raise RuntimeError("transient connection drop")
            return frozenset({"phase_queue"})

        listener = SimpleNamespace(wait=wait, close=lambda: closed.__setitem__(0, True), closed=closed)
        listeners.append(listener)
        return listener

    monkeypatch.setattr(store_notify, "listen", fake_listen)
    nap, close_wait = cli_chair._store_nap(runs)
    assert nap is not None and close_wait is not None
    assert listeners == []  # lazy until wait

    assert nap(1.0) is False  # first listener failed and was closed
    assert len(listeners) == 1 and listeners[0].closed == [True]

    assert nap(1.0) is True  # second call reconnected and received phase_queue
    assert len(listeners) == 2 and listeners[1].closed == [False]

    close_wait()
    assert listeners[1].closed == [True]

    # Verify chair_run.run closes via close_wait on exit as well.
    from test_chair_run import Rig

    rig = Rig(sleeps_before_interrupt=1)
    closed_by_run: list[bool] = []
    deps = rig.deps()
    from dataclasses import replace

    run(False, 1.0, True, replace(deps, close_wait=lambda: closed_by_run.append(True)))
    assert len(closed_by_run) >= 2


@linux_only
def test_bug_001_pid_alive_reaps_zombie_and_process_lands_respects_timeout(tmp_path: Path) -> None:
    """BUG-001: `chair.pid_alive` treats zombie children (and pid<=0) as dead; `ProcessLands._gone` enforces timeout_s."""
    assert chair.pid_alive(0) is False
    assert chair.pid_alive(-1) is False

    # Spawn a direct child that exits immediately; while unreaped it is a zombie, then pid_alive reaps it -> False.
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        stat_path = Path(f"/proc/{proc.pid}/stat")
        if stat_path.exists():
            state = stat_path.read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
            if state and state[0] == "Z":
                break
        time.sleep(0.02)
    assert chair.pid_alive(proc.pid) is False
    proc.wait()

    # ProcessLands._gone must also enforce timeout_s even when pid > 0 and alive(pid) claims True.
    action = {"kind": "land", "run": "r1", "task_id": "t1", "repo": "r", "initiative": "ini", "phase": "p1"}
    spec = LandSpec(land_key(action), action, ["x"], "r", 60.0, 1000.0, "h", 99999)
    spec_path, _ = paths_for(tmp_path, spec.key)
    spec_path.write_text(encode_spec(spec), encoding="utf-8")

    clock = [1050.0]
    sink = chair_land_sink.ProcessLands(
        tmp_path,
        SimpleNamespace(set_gate=lambda _g: None, pending=lambda _r: False, landing=lambda: [], collect=lambda: [], stop=lambda: None),
        lambda a, c, o: {"action": a, "status": "failed" if c else "done", "reason": o},
        lambda _r: 1,
        lambda _argv: 99999,
        lambda _pid: True,
        "h",
        lambda: clock[0],
    )
    assert sink.collect() == []
    clock[0] = 1061.0
    collected = sink.collect()
    assert len(collected) == 1 and collected[0]["status"] == "failed"


def test_bug_118_lander_connect_closes_on_migrate_error_and_cmd_run_rebuilds_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-118: `lander_ports.connect` closes `conn` on migrate error; `cmd_run` rebuilds dead/failed `ports`."""
    from harness import store_dialect, store_migrate

    closed: list[bool] = []
    fake_conn = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setattr(store_dialect, "connect", lambda _u: fake_conn)
    monkeypatch.setattr(run_store, "store_url_for", lambda _r: "sqlite:///unused")
    monkeypatch.setattr(store_migrate, "migrate", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("migrate boom")))

    with pytest.raises(RuntimeError, match="migrate boom"):
        lander_ports.connect(tmp_path)
    assert closed == [True]

    # Now test cmd_run recovery after a broken connection / failed pass.
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(lander_cli, "_workspace", lambda _a: (ws, {"workspace_dir": str(ws)}))
    monkeypatch.setattr(lander_cli, "tell_pass_failure", lambda _p, _t, f: f)

    built_conns: list[SimpleNamespace] = []
    built_from: list[str | None] = []

    def fake_build(_ws, _profile, *, worker: str | None = None, profile_path: str | None = None):
        idx = len(built_conns) + 1
        conn = SimpleNamespace(broken=False, closed=False, idx=idx, close=lambda: setattr(conn, "closed", True))
        built_conns.append(conn)
        built_from.append(profile_path)
        return SimpleNamespace(worker=worker or "w1", conn=conn, notify=lambda *_a: None)

    monkeypatch.setattr(lander_ports, "build", fake_build)

    passes: list[int] = []

    def fake_run_once(ports, run_lanes=None):
        passes.append(ports.conn.idx)
        if len(passes) == 1:
            ports.conn.broken = True
            raise OSError("server closed the connection unexpectedly")
        if len(passes) == 2:
            raise KeyboardInterrupt
        return []

    monkeypatch.setattr(lander, "run_once", fake_run_once)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    rc = lander_cli.cmd_run(argparse.Namespace(interval=1.0, profile="/p/profile.yaml"))
    assert rc == 0
    assert passes == [1, 2]
    assert set(built_from) == {"/p/profile.yaml"}, "a rebuilt port reads the profile the lander was started with"
    assert built_conns[0].closed is True
    assert built_conns[1].closed is True


def test_bug_117_courier_bus_locking_evict_purges_imported_and_cartridge_snapshot_uses_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-117: concurrent threads share `courier_bus` safely, `_evict` clears `_IMPORTED`, and `cartridge_snapshot` uses `_call`."""
    runs = tmp_path / "runs"
    runs.mkdir()
    url = f"sqlite:///{runs / 'shared.db'}"
    monkeypatch.setattr(courier_bus, "store_url", lambda _p: url)
    monkeypatch.setattr(courier_bus, "uses_store", lambda _p: True)
    monkeypatch.setattr(courier_bus, "_CONNECTIONS", {})
    monkeypatch.setattr(courier_bus, "_READERS", {})
    monkeypatch.setattr(courier_bus, "_IMPORTED", set())

    bus = tmp_path / "courier.jsonl"

    def write_worker(i: int) -> None:
        courier_bus.append_line(bus, json.dumps({"id": f"m-{i}"}))

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(write_worker, i) for i in range(40)]
        for f in futures:
            f.result()

    entries = courier.entries(courier.read_text(bus))
    assert len(entries) == 40

    # `_evict` must purge `{id(conn)}:*` from `_IMPORTED` so address reuse cannot skip importing.
    conn = courier_bus._CONNECTIONS[url]
    courier_bus._IMPORTED.add(f"{id(conn)}:{bus}")
    courier_bus._evict(url, "write", conn)
    assert not any(k.startswith(f"{id(conn)}:") for k in courier_bus._IMPORTED)

    # `cartridge_snapshot.latest_sha` retries via `courier_bus._call` if the cached connection fails.
    src = tmp_path / "cartridges"
    (src / "team").mkdir(parents=True)
    (src / "team" / "cartridge.yaml").write_text("k: v\n", encoding="utf-8")
    sha = cartridge_snapshot.publish(runs, src, by="test")

    class _DeadConn:
        closed = False

        def query_one(self, *_a, **_k):
            raise RuntimeError("broken socket")

        def close(self) -> None:
            self.closed = True

    dead = _DeadConn()
    courier_bus._CONNECTIONS[url] = dead
    assert cartridge_snapshot.latest_sha(runs) == sha
    assert dead.closed is True


def test_bug_028_concurrent_courier_file_appends_never_interleave_or_tear(tmp_path: Path) -> None:
    """BUG-028: concurrent `mcp_ports` / `courier.append_file` threads write intact JSON lines."""
    ws = tmp_path / "ws"
    (ws / "runs").mkdir(parents=True)
    bus = ws / "courier.jsonl"
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(f"workspace_dir: {ws}\n", encoding="utf-8")
    ports = mcp_ports.build({"workspace_dir": str(ws)}, profile_path, lambda: [])

    big_text = "x" * 10_000

    def send_one(i: int) -> str:
        return ports.send("chat_directive", {"tool": "cut_release", "version": f"1.0.{i}", "caller": big_text})

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = [f.result() for f in [pool.submit(send_one, i) for i in range(32)]]

    assert len(ids) == 32
    lines = bus.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 32
    parsed = [json.loads(line) for line in lines]
    assert {e["id"] for e in parsed} == set(ids)


def test_bug_008_caches_and_overrun_gather_isolation(tmp_path: Path) -> None:
    """BUG-008: StampCache, ReaderCache, ActionsCache, cached_checks, WorkerLands, and overrun tick isolation are thread-safe."""
    # 1. StampCache / ReaderCache / ActionsCache / cached_checks under concurrent threads.
    sc = chair_read_cache.StampCache(16)
    rc = chair_tick_cache.ReaderCache(time.monotonic)
    ac = chair_actions_cache.ActionsCache(
        full=lambda _r, _n, _w: [{"ts": "2026-11-01T00:00:00Z", "holder": "h", "kind": "k", "target": "t"}],
        tail=lambda _r, _c, _s: None,
    )
    checks = chair_read_idle_lands.cached_checks(lambda pr, _t: ([], []), {})

    def hammer(i: int) -> None:
        sc.get(f"k{i % 5}", (1, i % 3), lambda: i)
        sc.keep([f"k{j}" for j in range(5)])
        rc.get(f"r{i % 3}", ("work_items",), {"work_items": i % 2}, lambda: [i])
        ac.read(tmp_path, datetime(2026, 11, 2, tzinfo=UTC), 7)
        checks(f"pr-{i % 4}", 1.0)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for f in [pool.submit(hammer, i) for i in range(60)]:
            f.result()

    # 2. WorkerLands concurrent submit/landing/collect.
    from agent_tools import chair_land

    lw = chair_land.LandWorker(lambda: None, 30.0, time.monotonic, lambda _s: None)
    wl = WorkerLands(lw)
    wl.set_gate(CiGate(False, ""))
    for i in range(4):
        wl.submit({"kind": "land", "repo": f"r{i}", "initiative": "ini", "phase": f"p{i}"}, lambda: {"action": {}, "status": "done", "reason": "ok"})
    assert isinstance(wl.landing(), list)
    wl.collect()
    wl.stop()

    # 3. Overrun gather thread cannot corrupt next tick's _TickState or overwrite reported_repos after beat().
    ws = tmp_path / "ws"
    runs = ws / "runs"
    runs.mkdir(parents=True)
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(f"workspace_dir: {ws}\n", encoding="utf-8")

    deps = cli._chair_run_deps(runs, {}, "chair", 1, "h", False, lambda _l: None, profile_path, "files")
    entered = threading.Event()
    release = threading.Event()

    def slow_docket():
        entered.set()
        release.wait(5.0)
        return {"initiatives": [], "busy": 0}

    from dataclasses import replace

    # Simulate Tick 1 overrunning inside gather, followed by beat() starting Tick 2 before Tick 1 finishes.
    slow_facts = replace(deps.facts_deps, missing_repos=lambda: (entered.set(), release.wait(5.0), ["stale-repo"])[2])
    deps_tick1 = replace(deps, facts_deps=slow_facts, gather=lambda f, n: (f.missing_repos(), f.reported_repos()), facts_bound=0.05)

    deps_tick1.beat()
    with pytest.raises(chair_run.TickOverrun):
        _gather_bounded(deps_tick1, {}, datetime(2026, 11, 2, tzinfo=UTC), time.monotonic)
    assert entered.wait(2.0)

    # Tick 2 advances via beat() and writes an empty reported_repos.
    deps_tick1.beat()
    assert deps.facts_deps.reported_repos() == set()
    release.set()
    time.sleep(0.05)
    # Overrun Tick 1 must NOT have overwritten chair.reported_repos.json with ["stale-repo"]!
    assert cli_chair._read_reported_repos(runs) == set()


def test_bug_002_worker_beat_stops_expiring_first_and_runs_due_concurrently() -> None:
    """BUG-002: `worker.beat` marks expiring slots before RPCs and renews due slots concurrently under a pool."""
    t = [100.0]
    timings = phase_pick.DEFAULT_TIMINGS
    leases = worker.Leases(timings=timings)
    expiring = Claim("ship", "p-exp", 1, "2026-11-20T10:01:00Z", {"attempts": 1})
    healthy1 = Claim("ship", "p-h1", 1, "2026-11-20T10:01:00Z", {"attempts": 1})
    healthy2 = Claim("ship", "p-h2", 1, "2026-11-20T10:01:00Z", {"attempts": 1})

    # expiring was last_ok=63 (stop_at=100, already due to stop at t=100), while healthy1/healthy2 are due to beat at t=100.
    leases.add(healthy1, 90.0, worker.Running("ship.p-h1-1", 1001))
    leases.add(healthy2, 90.0, worker.Running("ship.p-h2-1", 1002))
    leases.add(expiring, 63.0, worker.Running("ship.p-exp-1", 1003))
    with leases.lock:
        for held in leases.entries.values():
            held.beat_due = 100.0

    stopped_order: list[str] = []

    # Both heartbeats meet at one barrier. A beat that ran them in sequence would leave the first waiting for the
    # second until the timeout; `beat` logs that failure and the first name is never recorded below.
    barrier = threading.Barrier(2)
    barrier_timeout_s = 10.0
    stopped_before: dict[str, bool] = {}
    passed: list[str] = []

    def barrier_heartbeat(claim: Claim) -> bool:
        stopped_before[claim.phase] = "p-exp" in stopped_order  # asserted outside: beat swallows a raise here
        barrier.wait(timeout=barrier_timeout_s)
        passed.append(claim.phase)
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        worker.beat(leases, barrier_heartbeat, lambda c, _r: stopped_order.append(c.phase), lambda: t[0], lambda _l: None, pool=pool)
    assert stopped_order == ["p-exp"]
    assert sorted(passed) == ["p-h1", "p-h2"]  # both passed the barrier, so each was running while the other waited
    assert stopped_before == {"p-h1": True, "p-h2": True}  # expiring slot was stopped before any heartbeat ran


def test_bug_010_worker_fill_settles_claim_on_launch_exception_and_handles_corrupt_chair_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-010: `worker.fill` settles/releases a claimed row when `ports.launch` raises; `launch` survives corrupt chair.json."""
    claim = Claim("ship", "p1", 1, "2026-11-20T10:01:00Z", {"attempts": 1})
    claims = [claim]
    released: list[tuple[Claim, str, int, bool]] = []
    leases = worker.Leases()

    ports = SimpleNamespace(
        name="w1",
        capacity=lambda: 1,
        old_runs=lambda: 0,
        claim=lambda _caps, _free: claims.pop(0) if claims else None,
        set_run=lambda _c, _r: True,
        launch=lambda _c, _set_run: (_ for _ in ()).throw(TimeoutError("set_run deadline")),
        release=lambda c, reason, wait_s, refund: released.append((c, reason, wait_s, refund)) or True,
        finish=lambda *_a: True,
        monotonic=lambda: 100.0,
        log=lambda _l: None,
    )

    made = worker.fill(ports, leases, ["linux"])
    assert made == 1
    assert len(leases) == 0  # not orphaned in leases
    assert len(released) == 1
    assert "set_run deadline" in released[0][1]

    # Corrupt chair.json must not crash worker_ports.launch (also BUG-125 part 2).
    ws = tmp_path / "ws"
    runs = ws / "runs"
    runs.mkdir(parents=True)
    (runs / "chair.json").write_text("{corrupt", encoding="utf-8")
    monkeypatch.setattr(run_store, "run_ids", lambda _r: set())
    monkeypatch.setattr("agent_tools.epic.live_runs", lambda *_a: [])
    monkeypatch.setattr(worker_ports.subprocess, "Popen", lambda *_a, **_k: (_ for _ in ()).throw(OSError("no cox")))

    from harness.store_migrate import open_store

    store_conn = open_store(f"sqlite:///{runs / 'cox.db'}", "2026-11-20T00:00:00Z")
    store_conn.close()
    monkeypatch.setattr(worker_ports.Store, "call", lambda _self, _fn: True)

    built, store_obj = worker_ports.build(ws, name="w1", declared=("linux",), lanes=1, version="1", machine_id="m1", log=lambda _l: None)
    try:
        result = built.launch(claim, lambda _run_id: True)
        assert isinstance(result, str) and "no cox" in result
    finally:
        store_obj.close()


def test_bug_121_chair_service_host_quotes_untrusted_values() -> None:
    """BUG-121: `sync_or_clone` and `install_steps` safely shell-quote path, url, checkout, and label."""
    evil_path = "/tmp/dir with 'quotes'; touch /tmp/pwned"
    evil_url = "https://example.com/repo.git; id"
    evil_label = "team's host; rm -rf /"
    cmd = chair_service_host.sync_or_clone(evil_path, evil_url, None)
    assert f"test -d {shlex.quote(evil_path)}" in cmd
    assert f"git clone {shlex.quote(evil_url)} {shlex.quote(evil_path)}" in cmd

    steps = chair_service_host.install_steps("h", "/opt/my root", {"coxswain": evil_url}, evil_url, evil_label)
    cd_cmd = steps[2][0][2]
    uv_cmd = steps[3][0][2]
    label_cmd = steps[4][0][2]
    assert cd_cmd.startswith(f"cd {shlex.quote('/opt/my root/coxswain')} && ")
    assert shlex.quote("/opt/my root/coxswain[traces,parquet,lake,postgres]") in uv_cmd
    assert label_cmd == f"cox chair service --install --label {shlex.quote(evil_label)}"


def test_bug_120_write_owner_only_and_overlaid_provider_profile_are_0600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BUG-120: `write_owner_only` and `_route_launch` write overlaid provider-profile.yaml with 0600 even under umask 0002."""
    secret_path = tmp_path / "runs" / "r1.provider-profile.yaml"
    previous = os.umask(0o002)
    try:
        file_modes.write_owner_only(secret_path, "storage_url: postgresql://u:secret@h/db\n")
    finally:
        os.umask(previous)
    assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600

    # End-to-end check on cli_route_launch._route_launch writing overlaid_path at 0600.
    ws = tmp_path / "ws"
    runs = ws / "runs"
    runs.mkdir(parents=True)
    pp = tmp_path / "shared-store.yaml"
    pp.write_text("storage_url: postgresql://u:secret@h/db\ntiers:\n  cheap: haiku\n  standard: sonnet\n  deep: opus\n", encoding="utf-8")
    harness_dir = tmp_path / "graphs"
    (harness_dir / ".venv" / "bin").mkdir(parents=True)
    (harness_dir / ".venv" / "bin" / "python").symlink_to(sys.executable)
    (harness_dir / "shell.py").write_text("", encoding="utf-8")
    cartridges_dir = tmp_path / "cartridges"
    (cartridges_dir / "base").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text(
        f"workspace_dir: {ws}\nprovider_profile: {pp}\nharness_dir: {harness_dir}\ncartridges_dir: {cartridges_dir}\nteam: base\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(cli_route_launch, "_local_lane_python", lambda *_a: SimpleNamespace(path="/usr/bin"))
    monkeypatch.setattr(cli_route_launch, "_toolchain_refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(cli_route_launch, "_usage_assessment", lambda *_a, **_k: None)
    monkeypatch.setattr("agent_tools.route.launch_gate", lambda *_a, **_k: (None, []))
    monkeypatch.setattr(cli_route_launch, "_recorded_chair_model", lambda *_a: "")
    monkeypatch.setattr(cli_route_launch, "_wait_for_exit", lambda *_a: 0)
    monkeypatch.setattr(cli_route_launch.subprocess, "Popen", lambda *_a, **_k: SimpleNamespace(pid=4321))
    monkeypatch.setattr("agent_tools.unit_children.detached", lambda p: p)
    monkeypatch.setattr("agent_tools.route.harness_argv", lambda *_a, **_k: ["python", "-m", "harness"])

    prev = os.umask(0o002)
    try:
        rc = cli.main([
            "route", "launch", "cos", "--profile", str(profile),
            "--tier-ceiling", "deep", "--no-claim",
        ])
    finally:
        os.umask(prev)
    assert rc == 0
    overlaid_files = list(runs.glob("*.provider-profile.yaml"))
    assert len(overlaid_files) == 1
    overlaid = overlaid_files[0]
    assert "postgresql://u:secret@h/db" in overlaid.read_text(encoding="utf-8")
    assert stat.S_IMODE(overlaid.stat().st_mode) == 0o600


def test_bug_125_chair_clear_corrupt_json_and_atomic_write_lease(tmp_path: Path) -> None:
    """BUG-125: `chair.clear` clears corrupt `chair.json` while `chair.read` still raises; `_write_lease` is atomic."""
    runs = tmp_path / "runs"
    runs.mkdir()
    chair.chair_path(runs).write_text("{corrupt", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        chair.read(runs)

    cleared = chair.clear(runs, force=True)
    assert cleared is not None and not chair.chair_path(runs).exists()

    chair.chair_path(runs).write_bytes(b"\xff\xfe")
    assert chair.clear(runs, force=False) is not None and not chair.chair_path(runs).exists()

    chair._write_lease(runs, "h1", 7)
    assert chair._read_lease(runs, "h1") == {"holder": "h1", "epoch": 7}
    assert not list(runs.glob("*.tmp"))


def test_bug_124_chair_smoke_atomic_write_hold_and_corrupt_read_hold(tmp_path: Path) -> None:
    """BUG-124: `write_hold` is atomic (no leftover tmp) and `read_hold` returns None on corrupt/non-object files."""
    runs_dir = str(tmp_path)
    hold_file = chair_smoke.hold_path(runs_dir)

    hold_file.write_text("{truncated", encoding="utf-8")
    assert chair_smoke.read_hold(runs_dir) is None

    hold_file.write_bytes(b"\xff\xfe")
    assert chair_smoke.read_hold(runs_dir) is None

    hold_file.write_text("[1, 2, 3]", encoding="utf-8")
    assert chair_smoke.read_hold(runs_dir) is None

    record = {
        "land": {"repo": "o/r", "pr": 1, "commit": "abc"},
        "failing_command": ["cox", "route", "context"],
        "tail": "boom",
        "cause": "smoke_failed",
    }
    chair_smoke.write_hold(runs_dir, record)
    assert chair_smoke.read_hold(runs_dir) == record
    assert not list(tmp_path.glob("*.tmp"))
