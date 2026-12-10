"""`cox worker restart --when-idle`: the pure core on literals, and the edge against a real SQLite store."""

from __future__ import annotations

import argparse
import socket
import sqlite3
from pathlib import Path

import pytest

from agent_tools import cli_worker, run_store, store_cli, worker_ports, worker_restart, worker_service
from harness import worker_identity

LANE = run_store.Lane
HOST = socket.gethostname()  # `cox worker restart` always drains this machine's own host
UNIT = "worker-unit"


NOW = "2026-12-06T00:00:00Z"
LATER_T, EARLIER_T = "2026-12-06T01:00:00Z", "2026-12-05T00:00:00Z"
HOSTS = [{"name": "host-a"}, {"name": "host-b"}, {"name": "host-c"}]


def _read(lanes=(), phases=(), now: str = NOW) -> worker_restart.Reading:
    return worker_restart.Reading(HOSTS, list(lanes), list(phases), now)


def _held(name: str, local: str, reading: worker_restart.Reading | None) -> int | None:
    runs = worker_restart.claim_runs(name, local, reading, name)  # a worker on its own host row, as a remote worker is
    return None if runs is None else len(runs)


def test_claims_count_the_live_lanes_on_the_host_and_not_a_lane_on_another_host() -> None:
    reading = _read([LANE("r1", "host-a", "t", "t"), LANE("r2", "host-a", "t", "t"), LANE("r3", "host-b", "t", "t")])
    assert _held("host-a", "host-c", reading) == 2
    assert _held("host-b", "host-c", reading) == 1


def test_a_lane_with_no_host_belongs_to_the_local_host_only() -> None:
    reading = _read([LANE("r1", None, "t", "t"), LANE("r2", "host-a", "t", "t")])
    assert _held("host-c", "host-c", reading) == 1
    assert _held("host-a", "host-c", reading) == 1


def test_a_lease_with_no_run_row_yet_is_a_claim_on_the_local_host() -> None:
    assert _held("host-c", "host-c", _read([LANE("fresh", None, "", "t")])) == 1


def test_a_phase_claimed_and_not_yet_launched_is_a_claim_but_one_with_a_live_lane_counts_once() -> None:
    held = {"state": "claimed", "claimed_by": "host-a", "lease_until": LATER_T, "run_id": ""}
    running = {**held, "run_id": "r1"}
    assert _held("host-a", "host-c", _read(phases=[held])) == 1
    assert _held("host-a", "host-c", _read([LANE("r1", "host-a", "t", "t")], [running])) == 1


def test_a_lapsed_a_ready_and_another_worker_s_phase_claim_hold_nothing() -> None:
    base = {"state": "claimed", "claimed_by": "host-a", "lease_until": LATER_T, "run_id": ""}
    phases = [{**base, "lease_until": EARLIER_T}, {**base, "state": "ready"}, {**base, "claimed_by": "host-b"}]
    assert _held("host-a", "host-c", _read(phases=phases)) == 0


def test_a_phase_lease_is_judged_by_the_reading_s_store_time_not_another_clock() -> None:
    held = {"state": "claimed", "claimed_by": "host-a", "lease_until": NOW, "run_id": ""}
    assert _held("host-a", "host-c", _read(phases=[held], now=EARLIER_T)) == 1
    assert _held("host-a", "host-c", _read(phases=[held], now=LATER_T)) == 0


def test_a_worker_with_its_own_hosts_row_holds_the_phases_claimed_under_its_name_and_the_lanes_of_the_local_host() -> None:
    hosts = [{"name": "custom"}, {"name": "host-c"}]
    held = {"state": "claimed", "claimed_by": "custom", "lease_until": LATER_T, "run_id": ""}
    other = {**held, "claimed_by": "host-c"}
    lanes = [LANE("r1", None, "t", "t"), LANE("r2", "host-c", "t", "t"), LANE("r3", "host-a", "t", "t")]
    reading = worker_restart.Reading(hosts, lanes, [held, other], NOW)
    assert worker_restart.claim_runs("custom", "host-c", reading) == ["r1", "r2", ""]
    assert worker_restart.claim_runs("host-c", "host-c", reading) == ["r1", "r2", ""]
    assert worker_restart.claim_runs("custom", "host-c", worker_restart.Reading(hosts[1:], [], [held], NOW)) is None


def test_a_restart_names_this_machine_s_host_or_a_worker_registered_by_this_machine() -> None:
    workers = [{"name": "custom", "machine_id": "m-1"}, {"name": "host-b", "machine_id": "m-2"}, {"name": "old"}]
    reading = worker_restart.Reading(HOSTS, [], [], NOW, workers)
    assert worker_restart.restart_target(None, "host-c", reading, "m-1") == "host-c"
    assert worker_restart.restart_target("host-c", "host-c", None, "m-1") == "host-c"
    assert worker_restart.restart_target("custom", "host-c", reading, "m-1") == "custom"
    assert worker_restart.restart_target("host-b", "host-c", reading, "m-1") is None
    assert worker_restart.restart_target("old", "host-c", reading, "") is None
    assert worker_restart.restart_target("custom", "host-c", None, "m-1") is None


def test_an_unreadable_store_or_a_missing_host_row_is_unknown_not_zero() -> None:
    assert _held("host-a", "host-c", None) is None
    assert _held("host-z", "host-c", _read()) is None


@pytest.mark.parametrize(
    ("remaining", "elapsed", "expected"),
    [(2, 10.0, "wait"), (0, 10.0, "restart"), (2, 30.0, "give_up"), (0, 30.0, "restart"), (None, 10.0, "wait"), (None, 30.0, "give_up")],
)
def test_the_wait_decision_waits_restarts_or_gives_up(remaining: int | None, elapsed: float, expected: str) -> None:
    assert worker_restart.wait_decision(remaining, elapsed, 30.0) == expected


@pytest.mark.parametrize(
    ("timed_out", "restart_exit", "activate_exit", "expected"),
    [(False, 0, 0, 0), (True, None, 0, 1), (False, 3, 0, 1), (False, 0, 1, 2), (True, None, 1, 2), (False, 3, 1, 2)],
)
def test_the_exit_code_is_two_when_activate_failed_one_when_not_restarted_or_failed_else_zero(
    timed_out: bool, restart_exit: int | None, activate_exit: int, expected: int,
) -> None:
    assert worker_restart.exit_code(timed_out, restart_exit, activate_exit) == expected


def test_the_wait_and_timeout_lines_say_when_the_claims_are_unknown() -> None:
    assert worker_restart.wait_line("host-a", None) == "wait host-a: claims unknown, the store could not be read; still waiting"
    assert worker_restart.timeout_line("host-a", None, 20) == "timeout host-a: claims unknown (the store could not be read) after 20s; not restarted"


def test_the_restart_argv_is_the_user_unit_on_linux_and_the_launchd_agent_on_darwin() -> None:
    assert worker_restart.restart_argv("linux", "coxswain-worker", 501) == ["systemctl", "--user", "restart", "coxswain-worker.service"]
    assert worker_restart.restart_argv("darwin", "coxswain-worker", 501) == ["launchctl", "kickstart", "-k", "gui/501/coxswain-worker"]
    assert worker_restart.restart_argv("win32", "coxswain-worker", 501) == []


def test_the_default_restart_target_is_what_worker_service_install_writes(tmp_path: Path) -> None:
    linux = worker_service.default_unit("linux")
    assert worker_restart.restart_argv("linux", linux, 501) == ["systemctl", "--user", "restart", worker_service.unit_path(tmp_path).name]
    unit = worker_service.unit_text(["cox", "worker", "run"], str(tmp_path), None, None, None)
    assert "ExecStart=" in unit and worker_service.unit_path(tmp_path).name == f"{linux}.service"
    darwin = worker_service.default_unit("darwin")
    assert worker_restart.restart_argv("darwin", darwin, 501)[-1] == f"gui/501/{darwin}"
    plist = worker_service.plist_text(["cox", "worker", "run"], str(tmp_path), "/usr/bin", None, None)
    assert f"<string>{darwin}</string>" in plist and worker_service.plist_path(tmp_path).stem == darwin
    assert worker_service.default_unit("win32") == "" and worker_restart.restart_argv("win32", "", 501) == []


class Machine:
    """A fake clock and sleep that move together, and the runner's calls; each sleep may end lanes."""

    def __init__(self, runs: Path, ends: dict[int, list[str]]) -> None:
        self.runs, self.ends = runs, ends
        self.now, self.sleeps, self.ran, self.states, self.row = 0.0, 0, [], [], HOST

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        self.states.append(_state(self.runs, self.row))
        if self.drop_leases:
            _sql(self.runs, "ALTER TABLE leases RENAME TO leases_gone")
            self.drop_leases = False
        for name in self.ends.get(self.sleeps, []):
            _sql(self.runs, "UPDATE leases SET expires_at = '1970-01-01T00:00:00Z' WHERE name = ?", name)

    def run(self, argv: list[str]) -> int:
        self.ran.append(argv)
        return self.exit_code

    exit_code = 0
    drop_leases = False


def _sql(runs: Path, statement: str, *args: str) -> None:
    conn = sqlite3.connect(runs / "cox.db")
    conn.execute(statement, args)
    conn.commit()
    conn.close()


def _state(runs: Path, name: str = HOST) -> str:
    return str(next(r["state"] for r in run_store.hosts(runs) if r["name"] == name))


def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lanes: tuple[str, ...]) -> tuple[argparse.Namespace, Path]:
    runs = tmp_path / "ws" / "runs"
    runs.mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"workspace_dir: {tmp_path / 'ws'}\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_TOOLS_PROFILE", str(profile))
    monkeypatch.delenv("COX_SESSION_LABEL", raising=False)
    code, out = store_cli.runner(runs)(["host", "upsert", HOST, "--ssh", HOST, "--capacity", "2", "--by", "setup"])
    assert code == 0, out
    for name in lanes:
        _sql(runs, "INSERT INTO runs (run_id, launched_at, host) VALUES (?, '2026-12-01T00:00:00Z', ?)", f"{name}-1", HOST)
        _sql(runs, "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES (?, 'lane', 1, '2026-12-01T00:00:00Z', '2099-01-01T00:00:00Z')", f"runs:{name}")
    return argparse.Namespace(profile=str(profile), name=None, unit=UNIT, when_idle=True, timeout=20), runs


def _drive(args: argparse.Namespace, machine: Machine, platform: str = "linux") -> int:
    return cli_worker._worker_restart(args, machine.clock, machine.sleep, machine.run, platform)


def test_lanes_that_end_after_a_few_polls_are_waited_for_and_the_restart_comes_after_the_last(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship", "docs"))
    machine = Machine(runs, {2: ["runs:ship"], 3: ["runs:docs"]})
    assert _drive(args, machine) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(" ")[0] for line in lines] == ["drain", "wait", "wait", "wait", "wait", "restart", "activate"]
    assert lines[1:5] == [f"wait {HOST}: 2 claims left", f"wait {HOST}: 2 claims left", f"wait {HOST}: 1 claim left", f"wait {HOST}: no claims left"]
    assert machine.ran == [["systemctl", "--user", "restart", f"{UNIT}.service"]]
    assert machine.states == ["draining"] * 3  # the host claims nothing new while it waits
    assert _state(runs) == "active"


def test_with_no_unit_given_the_restart_runs_the_unit_the_installer_writes_after_the_lanes_end(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship",))
    machine = Machine(runs, {2: ["runs:ship"]})
    assert _drive(argparse.Namespace(**{**vars(args), "unit": None}), machine) == 0
    assert machine.ran == [["systemctl", "--user", "restart", worker_service.UNIT_NAME]]
    assert [line.split(" ")[0] for line in capsys.readouterr().out.splitlines()][-2:] == ["restart", "activate"]
    assert _state(runs) == "active"


def test_with_no_unit_given_a_timeout_still_restarts_nothing_and_activates_again(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship",))
    machine = Machine(runs, {})
    assert _drive(argparse.Namespace(**{**vars(args), "unit": None}), machine) == 1
    assert capsys.readouterr().out.splitlines()[-1] == f"activate {HOST}: active again"
    assert machine.ran == [] and _state(runs) == "active"


def test_lanes_that_never_end_time_out_without_a_restart_and_the_host_is_active_again(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship",))
    machine = Machine(runs, {})
    assert _drive(args, machine) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == [f"timeout {HOST}: 1 claim still held after 20s; not restarted", f"activate {HOST}: active again"]
    assert not any(line.startswith("restart") for line in lines)
    assert machine.ran == []
    assert _state(runs) == "active"


def test_a_lease_with_no_run_row_is_waited_for_and_an_unreadable_store_mid_wait_never_restarts(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    _sql(runs, "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES ('runs:fresh', 'lane', 1, '2026-12-01T00:00:00Z', '2099-01-01T00:00:00Z')")
    machine = Machine(runs, {2: ["runs:fresh"]})
    assert _drive(args, machine) == 0
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("wait")] == [
        f"wait {HOST}: 1 claim left", f"wait {HOST}: 1 claim left", f"wait {HOST}: no claims left"]
    args, runs = _store(tmp_path / "second", monkeypatch, ("ship",))
    broken = Machine(runs, {})
    broken.drop_leases = True  # the store blips after the first poll: the leases table is unreadable, so no lane is "gone"
    assert _drive(args, broken) == 1
    out = capsys.readouterr().out
    assert f"wait {HOST}: claims unknown, the store could not be read; still waiting" in out
    assert "restart" not in [line.split(" ")[0] for line in out.splitlines()]
    assert broken.ran == []


def test_a_restart_that_exits_non_zero_activates_the_host_again_and_exits_non_zero(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    machine = Machine(runs, {})
    machine.exit_code = 3
    assert _drive(args, machine, "darwin") == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines] == [f"drain {HOST}", f"wait {HOST}", f"restart {HOST}", f"restart {HOST}", f"activate {HOST}"]
    assert lines[3] == f"restart {HOST}: failed with exit 3"
    assert machine.ran[0][:3] == ["launchctl", "kickstart", "-k"]
    assert _state(runs) == "active"


class _InterruptedWait(Machine):
    """A KeyboardInterrupt, raised by hand, arrives during the second sleep of the wait."""

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        if self.sleeps == 2:
            raise KeyboardInterrupt


class _InterruptedRestart(Machine):
    def run(self, argv: list[str]) -> int:
        raise KeyboardInterrupt


def test_an_interrupt_during_the_wait_activates_the_host_again_and_restarts_nothing(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship",))
    machine = _InterruptedWait(runs, {})
    with pytest.raises(KeyboardInterrupt):
        _drive(args, machine)
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == [f"interrupted {HOST}: activating again", f"activate {HOST}: active again"]
    assert machine.states == ["draining", "draining"]
    assert machine.ran == []
    assert _state(runs) == "active"


def test_an_interrupt_during_the_restart_activates_the_host_again(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    with pytest.raises(KeyboardInterrupt):
        _drive(args, _InterruptedRestart(runs, {}))
    assert capsys.readouterr().out.splitlines()[-1] == f"activate {HOST}: active again"
    assert _state(runs) == "active"


def test_a_host_name_that_is_not_this_machine_is_refused_before_anything_is_drained(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    machine = Machine(runs, {})
    assert _drive(argparse.Namespace(**{**vars(args), "name": "other-host"}), machine) == 1
    assert capsys.readouterr().out == worker_restart.mismatch_line("other-host", HOST) + "\n"
    assert machine.ran == []
    assert next(r["updated_by"] for r in run_store.hosts(runs)) == "setup"
    assert _state(runs) == "active"


def _register(runs: Path, name: str, with_host_row: bool) -> None:
    """A worker of this machine in the store, and optionally the hosts row of its own name."""
    machine = worker_identity.machine_id(runs.parent)
    columns = "name, capabilities_json, lanes, threads, state, version, doctor_json, doctor_at, started_at, beat_at, machine_id"
    _sql(runs, f"INSERT INTO workers ({columns}) VALUES (?, '[]', '1', '0', 'up', '1.0', '{{}}', 't', 't', 't', ?)", name, machine)
    if with_host_row:
        code, out = store_cli.runner(runs)(["host", "upsert", name, "--ssh", name, "--capacity", "2", "--by", "setup"])
        assert code == 0, out


def test_a_worker_named_unlike_its_host_is_drained_waited_for_and_activated_by_its_own_hosts_row(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship",))
    _register(runs, "custom", with_host_row=True)
    machine = Machine(runs, {2: ["runs:ship"]})
    machine.row = "custom"
    assert _drive(argparse.Namespace(**{**vars(args), "name": "custom"}), machine) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("drain custom") and lines[-1] == "activate custom: active again"
    assert machine.states == ["draining"] * 2  # the row `custom` the worker reads for capacity, not only the host row
    assert next(r["updated_by"] for r in run_store.hosts(runs) if r["name"] == HOST) == "setup"
    assert _state(runs, "custom") == "active"


def test_a_registered_worker_with_no_hosts_row_of_its_own_is_refused_with_nothing_written(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    _register(runs, "custom", with_host_row=False)
    machine = Machine(runs, {})
    assert _drive(argparse.Namespace(**{**vars(args), "name": "custom"}), machine) == 1
    assert capsys.readouterr().out == worker_restart.no_host_row_line("custom") + "\n"
    assert machine.ran == []
    assert next(r["updated_by"] for r in run_store.hosts(runs)) == "setup"


def test_the_claims_reading_carries_the_store_s_time_and_counts_a_lease_live_by_it(tmp_path, monkeypatch):
    _, runs = _store(tmp_path, monkeypatch, ("ship",))
    reading = worker_ports.read_claims(runs)
    assert reading is not None
    assert reading.now < "2099-01-01T00:00:00Z"
    assert _held(HOST, HOST, reading) == 1
    # a clock far ahead of the store's would call that lease lapsed; the reading is not built from one
    assert run_store.host_leases(runs, "2999-01-01T00:00:00Z")[1] == []


def test_a_restart_without_when_idle_refuses_and_writes_nothing(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    machine = Machine(runs, {})
    assert _drive(argparse.Namespace(**{**vars(args), "when_idle": False}), machine) == 1
    assert "--when-idle" in capsys.readouterr().out
    assert machine.ran == []
    assert next(r["updated_by"] for r in run_store.hosts(runs)) == "setup"


def test_a_negative_timeout_is_refused_and_writes_nothing(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    machine = Machine(runs, {})
    assert _drive(argparse.Namespace(**{**vars(args), "timeout": -1}), machine) == 1
    assert capsys.readouterr().out == "refused: --timeout must be 0 or more seconds\n"
    assert machine.ran == []
    assert _state(runs) == "active"


def test_a_zero_timeout_restarts_when_the_host_holds_nothing_at_the_first_poll(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    machine = Machine(runs, {})
    assert _drive(argparse.Namespace(**{**vars(args), "timeout": 0}), machine) == 0
    assert [line.split(" ")[0] for line in capsys.readouterr().out.splitlines()] == ["drain", "wait", "restart", "activate"]
    assert len(machine.ran) == 1


def test_a_platform_with_no_service_manager_refuses_before_draining(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    assert _drive(args, Machine(runs, {}), "win32") == 1
    assert capsys.readouterr().out == worker_restart.unsupported_line("win32") + "\n"
    assert _state(runs) == "active"


class _HostGoneOnRestart(Machine):
    """The service manager's run also removes the host row, so the activate that follows has nothing to write."""

    def run(self, argv: list[str]) -> int:
        _sql(self.runs, "DELETE FROM hosts WHERE name = ?", HOST)
        return super().run(argv)


def test_an_activate_that_fails_after_the_restart_exits_two_and_says_the_host_is_still_draining(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    assert _drive(args, _HostGoneOnRestart(runs, {})) == 2
    out = capsys.readouterr().out
    assert f"{HOST} is still draining" in out
    assert "could not activate" in out
