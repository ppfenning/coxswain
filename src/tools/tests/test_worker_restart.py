"""`cox worker restart --when-idle`: the pure core on literals, and the edge against a real SQLite store."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

import pytest

from agent_tools import cli, cli_worker, run_store, store_cli, worker_restart

LANE = run_store.Lane


def test_claims_count_the_live_lanes_on_the_host_and_not_a_lane_on_another_host() -> None:
    lanes = [LANE("r1", "host-a", "t", "t"), LANE("r2", "host-a", "t", "t"), LANE("r3", "host-b", "t", "t")]
    assert worker_restart.claims_held("host-a", "host-c", lanes, {"name": "host-a"}) == 2
    assert worker_restart.claims_held("host-b", "host-c", lanes, {"name": "host-b"}) == 1


def test_a_lane_with_no_host_belongs_to_the_local_host_only() -> None:
    lanes = [LANE("r1", None, "t", "t"), LANE("r2", "host-a", "t", "t")]
    assert worker_restart.claims_held("host-c", "host-c", lanes, {"name": "host-c"}) == 1
    assert worker_restart.claims_held("host-a", "host-c", lanes, {"name": "host-a"}) == 1


def test_a_host_with_no_row_holds_no_claim() -> None:
    assert worker_restart.claims_held("host-a", "host-c", [LANE("r1", "host-a", "t", "t")], None) == 0


@pytest.mark.parametrize(
    ("remaining", "elapsed", "expected"),
    [(2, 10.0, "wait"), (0, 10.0, "restart"), (2, 30.0, "give_up"), (0, 30.0, "restart")],
)
def test_the_wait_decision_waits_restarts_or_gives_up(remaining: int, elapsed: float, expected: str) -> None:
    assert worker_restart.wait_decision(remaining, elapsed, 30.0) == expected


def test_the_restart_argv_is_the_user_unit_on_linux_and_the_launchd_agent_on_darwin() -> None:
    assert worker_restart.restart_argv("linux", "coxswain-worker", 501) == ["systemctl", "--user", "restart", "coxswain-worker.service"]
    assert worker_restart.restart_argv("darwin", "coxswain-worker", 501) == ["launchctl", "kickstart", "-k", "gui/501/coxswain-worker"]
    assert worker_restart.restart_argv("win32", "coxswain-worker", 501) == []


def test_the_report_lines_name_the_step_and_the_host() -> None:
    assert worker_restart.wait_line("host-a", 1) == "wait host-a: 1 claim left"
    assert worker_restart.wait_line("host-a", 0) == "wait host-a: no claims left"
    assert worker_restart.timeout_line("host-a", 2, 30) == "timeout host-a: 2 claims still held after 30s; not restarted"
    assert "--when-idle" in worker_restart.refusal_line()
    assert worker_restart.STEPS == ("drain", "wait", "restart", "activate")


class Machine:
    """A fake clock and sleep that move together, and the runner's calls; each sleep may end lanes."""

    def __init__(self, runs: Path, ends: dict[int, list[str]]) -> None:
        self.runs, self.ends = runs, ends
        self.now, self.sleeps, self.ran, self.states = 0.0, 0, [], []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        self.states.append(_state(self.runs))
        for name in self.ends.get(self.sleeps, []):
            _sql(self.runs, "UPDATE leases SET expires_at = '1970-01-01T00:00:00Z' WHERE name = ?", name)
        run_store._lease_rows.cache_clear()  # the lease table is read once per two seconds; a poll must see the end

    def run(self, argv: list[str]) -> int:
        self.ran.append(argv)
        return self.exit_code

    exit_code = 0


def _sql(runs: Path, statement: str, *args: str) -> None:
    conn = sqlite3.connect(runs / "cox.db")
    conn.execute(statement, args)
    conn.commit()
    conn.close()


def _state(runs: Path) -> str:
    return str(next(r["state"] for r in run_store.hosts(runs) if r["name"] == "host-a"))


def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lanes: tuple[str, ...]) -> tuple[argparse.Namespace, Path]:
    runs = tmp_path / "ws" / "runs"
    runs.mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"workspace_dir: {tmp_path / 'ws'}\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_TOOLS_PROFILE", str(profile))
    monkeypatch.delenv("COX_SESSION_LABEL", raising=False)
    code, out = store_cli.runner(runs)(["host", "upsert", "host-a", "--ssh", "host-a", "--capacity", "2", "--by", "setup"])
    assert code == 0, out
    for name in lanes:
        _sql(runs, "INSERT INTO runs (run_id, launched_at, host) VALUES (?, '2026-12-01T00:00:00Z', 'host-a')", f"{name}-1")
        _sql(runs, "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES (?, 'lane', 1, '2026-12-01T00:00:00Z', '2099-01-01T00:00:00Z')", f"runs:{name}")
    run_store._lease_rows.cache_clear()
    return argparse.Namespace(profile=str(profile), name="host-a", when_idle=True, timeout=20), runs


def _drive(args: argparse.Namespace, machine: Machine, platform: str = "linux") -> int:
    return cli_worker._worker_restart(args, machine.clock, machine.sleep, machine.run, platform)


def test_lanes_that_end_after_a_few_polls_are_waited_for_and_the_restart_comes_after_the_last(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship", "docs"))
    machine = Machine(runs, {2: ["runs:ship"], 3: ["runs:docs"]})
    assert _drive(args, machine) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(" ")[0] for line in lines] == ["drain", "wait", "wait", "wait", "wait", "restart", "activate"]
    assert lines[1:5] == ["wait host-a: 2 claims left", "wait host-a: 2 claims left", "wait host-a: 1 claim left", "wait host-a: no claims left"]
    assert machine.ran == [["systemctl", "--user", "restart", "coxswain-worker.service"]]
    assert machine.states == ["draining"] * 3  # the host claims nothing new while it waits
    assert _state(runs) == "active"


def test_lanes_that_never_end_time_out_without_a_restart_and_the_host_is_active_again(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ("ship",))
    machine = Machine(runs, {})
    assert _drive(args, machine) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == ["timeout host-a: 1 claim still held after 20s; not restarted", "activate host-a: active again"]
    assert not any(line.startswith("restart") for line in lines)
    assert machine.ran == []
    assert _state(runs) == "active"


def test_a_restart_that_exits_non_zero_activates_the_host_again_and_exits_non_zero(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    machine = Machine(runs, {})
    machine.exit_code = 3
    assert _drive(args, machine, "darwin") == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines] == ["drain host-a", "wait host-a", "restart host-a", "restart host-a", "activate host-a"]
    assert lines[3] == "restart host-a: failed with exit 3"
    assert machine.ran[0][:3] == ["launchctl", "kickstart", "-k"]
    assert _state(runs) == "active"


def test_a_restart_without_when_idle_refuses_and_writes_nothing(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    machine = Machine(runs, {})
    assert _drive(argparse.Namespace(**{**vars(args), "when_idle": False}), machine) == 1
    assert "--when-idle" in capsys.readouterr().out
    assert machine.ran == []
    assert next(r["updated_by"] for r in run_store.hosts(runs)) == "setup"


def test_a_platform_with_no_service_manager_refuses_before_draining(tmp_path, monkeypatch, capsys):
    args, runs = _store(tmp_path, monkeypatch, ())
    assert _drive(args, Machine(runs, {}), "win32") == 1
    assert capsys.readouterr().out == worker_restart.unsupported_line("win32") + "\n"
    assert _state(runs) == "active"


def test_restart_is_registered_in_the_worker_group_with_its_handler() -> None:
    entry = next(c for c in cli.WORKER_COMMANDS if c.name == "restart")
    assert entry.handler == "agent_tools.cli:_worker_restart"
    assert [a.flags[0] for a in entry.args] == ["name", "--when-idle", "--timeout", "--profile"]
