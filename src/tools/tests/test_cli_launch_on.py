import datetime
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys

import pytest
from test_route_cli import _init_repo, _unmeasured_window, _wait_for, _write_harness, _write_provider_profile

from agent_tools import cli, route, run_store, usage_window
from agent_tools.cli import main
from agent_tools.remote_argv import auth_status_argv, ssh_argv

needs_rsync = pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync is not installed")
SSH_BOUND = ["ssh", "-o", "ConnectTimeout=30", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3"]
RSYNC_BOUND = ["rsync", "-a", "--timeout=30", "-e", "ssh -o ConnectTimeout=30"]


pytestmark = pytest.mark.usefixtures("board_store")


@pytest.fixture(autouse=True)
def _no_ccusage(monkeypatch):
    monkeypatch.setattr(usage_window, "gather", _unmeasured_window)


@pytest.fixture(autouse=True)
def _logged_in_host(monkeypatch):
    """The host's `claude auth status`; ssh never runs. A test overrides it to refuse the launch."""
    monkeypatch.setattr(cli, "_host_auth_output", lambda argv: '{"loggedIn": true}')


def _setup(tmp_path):
    """A workspace with one epic, a clean repo, and a profile whose lane host `box` is a local directory."""
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    (initiative_dir / "p1").mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    (initiative_dir / "p1" / "t.md").write_text("---\nid: t\nstate: ready\n---\n\nBody\n")
    remote = tmp_path / "remote"
    (remote / "work").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    (tmp_path / "cartridges" / "acme").mkdir(parents=True)
    (tmp_path / "cartridges" / "acme" / "cartridge.yaml").write_text("team: acme\n")
    profile.write_text(
        "team: acme\n"
        f"harness_dir: {harness_dir}\n"
        f"workspace_dir: {ws}\n"
        f"cartridges_dir: {tmp_path / 'cartridges'}\n"
        "provider_profile: /opt/providers/acme.yaml\n"
        "lane_hosts:\n"
        f"  - {{name: box, ssh: me@box, workspace_dir: {remote}}}\n"
    )
    argv = ["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)]
    return ws, remote, argv


def _run_files(ws):
    """Names in runs/, without chair.json: the leader guard claims the loop before any launch."""
    # The store is the board and lives in runs/: its own files and the export's dotfiles are not run files.
    store_files = ("cox.db", "cox.db-wal", "cox.db-shm")
    return sorted(p.name for p in (ws / "runs").iterdir()
                  if p.name != "chair.json" and p.name not in store_files and not p.name.startswith("."))


def _fake_edge(monkeypatch, calls, codes=None, real_rsync=False):
    """Records every argv and returns `codes[step]`, default 0; ssh never runs, rsync runs only with `real_rsync`.

    The harness sync, repo sync and launch steps are all an ssh argv, so `step` is "harness", "sync" or "ssh" (launch)
    by content, not argv[0]: the harness sync is the one whose command ends in `/harness`."""
    codes = codes or {}

    def edge(cwd):
        def run(argv):
            calls.append(argv)
            if argv[0] == "rsync":
                if real_rsync:
                    return subprocess.run(argv, cwd=cwd).returncode
                return codes.get("rsync", 0)
            if argv[0] == "ssh" and "route launch epic" not in argv[-1]:
                return codes.get("harness" if argv[-1].endswith("/harness") else "sync", 0)
            return codes.get("ssh", 0)

        return run, lambda path: path

    monkeypatch.setattr(cli, "_remote_edge", edge)


def _no_local_process(monkeypatch):
    """The gates run git through Popen; only the detached harness launch is refused."""
    real = subprocess.Popen

    def guarded(*args, **kwargs):
        assert not kwargs.get("start_new_session"), "a local lane was started"
        return real(*args, **kwargs)

    monkeypatch.setattr(cli.subprocess, "Popen", guarded)


@needs_rsync
def test_on_copies_the_initiative_starts_the_lane_and_writes_only_the_remote_record(tmp_path, monkeypatch, capsys):
    ws, remote, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls, real_rsync=True)
    _no_local_process(monkeypatch)
    rc = main([*argv, "--on", "box", "--label", "lbl"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "run demo-1" in out and "host box" in out
    assert (remote / "work" / "demo" / "p1" / "t.md").exists()
    assert calls[3][0] == "ssh" and "--run-id demo-1" in calls[3][-1] and "--label lbl" in calls[3][-1]
    record = json.loads((ws / "runs" / "demo-1.remote.json").read_text())
    assert set(record) == {"host", "launched_at", "repo", "initiative"} and record["host"] == "box" and record["initiative"] == "demo"
    assert record["repo"] == argv[argv.index("--repo") + 1]
    assert _run_files(ws) == ["demo-1.remote.json"]


def test_on_dry_run_prints_the_rsync_and_ssh_argvs_and_starts_nothing(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    rc = main([*argv, "--on", "box", "--no-claim", "--dry-run"])
    lines = capsys.readouterr().out.splitlines()
    assert rc == 0
    assert [line.split()[1] for line in lines if line.startswith("dry-run: ")] == ["rsync", "ssh"]
    assert "host box" in lines
    assert not [line for line in lines if line.split(" ")[0] in {"pid", "log", "trace"}]
    assert calls == []
    assert _run_files(ws) == []


def _add_cartridge(ws, text="team: acme\n"):
    """A cartridge in the chair's workspace, as `cartridges/<team>/cartridge.yaml`."""
    path = ws / "cartridges" / "acme" / "cartridge.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _dry_run_verbs(out):
    """The printed `dry-run:` argv lines, in order; a decompose's `would write` line is not an argv."""
    return [line.removeprefix("dry-run: ") for line in out.splitlines() if line.startswith(("dry-run: rsync", "dry-run: ssh"))]


def test_on_dry_run_prints_the_cartridges_rsync_and_check_before_the_epic_launch(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    _add_cartridge(ws)
    calls = []
    _fake_edge(monkeypatch, calls)
    rc = main([*argv, "--on", "box", "--no-claim", "--dry-run"])
    plan = _dry_run_verbs(capsys.readouterr().out)
    assert rc == 0
    assert [line.split()[0] for line in plan] == ["rsync", "rsync", "rsync", "ssh"]
    assert "--delete" in plan[1] and "cartridges" in plan[1] and "cartridges" in plan[2]
    assert "route launch epic" in plan[3]
    assert calls == []


def test_on_dry_run_of_a_decompose_prints_the_cartridges_rsync_and_check_before_the_launch(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    _add_cartridge(ws)
    (ws / "intake").mkdir()
    idea = ws / "intake" / "idea.md"
    idea.write_text(f"---\ntitle: Idea\nrepo: {tmp_path / 'repo'}\n---\n\nbody\n")
    profile = argv[argv.index("--profile") + 1]
    calls = []
    _fake_edge(monkeypatch, calls)
    box = cli.lane_hosts.LaneHost("box", "me@box", str(tmp_path / "remote"))
    # A decompose has no --on: the hosts table places it, so the placement is the seam.
    monkeypatch.setattr(cli, "_lane_host_or_refuse", lambda a, profile: (box, None))
    rc = main([
        "route", "launch", "decompose", "--profile", profile, "--idea", str(idea), "--initiative-id", "fix-thing",
        "--no-claim", "--dry-run",
    ])
    out = capsys.readouterr().out
    plan = _dry_run_verbs(out)
    assert rc == 0, out
    assert [line.split()[0] for line in plan] == ["rsync", "rsync", "rsync", "ssh"]
    assert "cartridges" in plan[1] and "cartridges" in plan[2]
    assert "route launch decompose" in plan[3]
    assert calls == []


@needs_rsync
def test_on_copies_a_changed_cartridge_yaml_into_the_host_workspace(tmp_path, monkeypatch, capsys):
    ws, remote, argv = _setup(tmp_path)
    cartridge = _add_cartridge(ws, "team: acme\nversion: 1\n")
    (remote / "cartridges" / "acme").mkdir(parents=True)
    stale = remote / "cartridges" / "acme" / "cartridge.yaml"
    stale.write_text("team: acme\nversion: 0\n")
    os.utime(stale, (1_000_000_000, 1_000_000_000))  # rsync skips a same-size file with the same mtime; the host copy is older
    cartridge.write_text("team: acme\nversion: 2\n")
    _fake_edge(monkeypatch, [], real_rsync=True)
    _no_local_process(monkeypatch)
    rc = main([*argv, "--on", "box", "--label", "lbl"])
    assert rc == 0, capsys.readouterr().out
    assert (remote / "cartridges" / "acme" / "cartridge.yaml").read_text() == "team: acme\nversion: 2\n"


def test_on_dry_run_without_a_cartridges_directory_prints_only_the_rsync_and_ssh_plan(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    assert not (ws / "cartridges").exists()
    _fake_edge(monkeypatch, [])
    rc = main([*argv, "--on", "box", "--no-claim", "--dry-run"])
    plan = _dry_run_verbs(capsys.readouterr().out)
    assert rc == 0
    assert [line.split()[0] for line in plan] == ["rsync", "ssh"]
    assert not [line for line in plan if "cartridges" in line.split("route launch")[0]]


def test_on_an_unknown_host_exits_non_zero_and_writes_nothing(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    rc = main([*argv, "--on", "nowhere"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "unknown lane host: nowhere" in out and "configured: box" in out
    assert calls == []
    assert list((ws / "runs").iterdir()) == []  # refused before the loop is claimed


def test_on_a_host_not_logged_in_refuses_before_copying_and_writes_no_remote_record(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    calls, asked = [], []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    monkeypatch.setattr(cli, "_host_auth_output", lambda a: asked.append(a) or '{"loggedIn": false}')
    rc = main([*argv, "--on", "box"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "routing: launch on box failed at auth: claude auth: not logged in on the host (run claude auth login there)" in out
    assert asked == [ssh_argv("me@box", auth_status_argv())]
    assert calls == []
    assert _run_files(ws) == []


def test_on_a_host_whose_auth_status_is_unreadable_the_refusal_keeps_the_claude_auth_wording(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    monkeypatch.setattr(cli, "_host_auth_output", lambda a: "sh: claude: command not found")
    rc = main([*argv, "--on", "box"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "failed at auth: claude auth: status unreadable: sh: claude: command not found" in out
    assert calls == []


@pytest.mark.parametrize("failing", ["rsync", "ssh"])
def test_on_a_failed_launch_step_exits_non_zero_and_writes_no_remote_record(tmp_path, monkeypatch, capsys, failing):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls, {failing: 1})
    _no_local_process(monkeypatch)
    rc = main([*argv, "--on", "box"])
    out = capsys.readouterr().out
    assert rc == 2
    assert f"failed at {failing}" in out
    assert calls[-1][0] == failing
    assert _run_files(ws) == []


def test_on_a_failed_harness_sync_exits_non_zero_before_the_repo_sync_and_writes_no_remote_record(
    tmp_path, monkeypatch, capsys
):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls, {"harness": 1})
    _no_local_process(monkeypatch)
    rc = main([*argv, "--on", "box"])
    out = capsys.readouterr().out
    assert rc == 2
    assert f"routing: launch on box failed at harness: updating the harness at {tmp_path / 'harness'} on box exited 1" in out
    assert [c[0] for c in calls] == ["rsync", "ssh"]
    assert _run_files(ws) == []


@pytest.mark.parametrize("planted", [["demo-7.remote.json"], ["demo-7.log", "demo-7.pid"], ["demo-7:t.json"]])
@pytest.mark.parametrize("extra", [[], ["--on", "box"]])
def test_run_id_whose_files_are_in_runs_is_refused_and_nothing_is_overwritten(tmp_path, monkeypatch, capsys, extra, planted):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    for name in planted:
        (ws / "runs" / name).write_text("before")
    rc = main([*argv, "--run-id", "demo-7", *extra])
    out = capsys.readouterr().out
    assert rc == 2
    assert "run id demo-7 is already taken" in out
    assert calls == []
    assert _run_files(ws) == sorted(planted)
    assert all((ws / "runs" / name).read_text() == "before" for name in planted)


def test_a_second_on_launch_with_the_first_runs_id_is_refused_and_keeps_its_record(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    assert main([*argv, "--on", "box"]) == 0
    first = (ws / "runs" / "demo-1.remote.json").read_text()
    rc = main([*argv, "--on", "box", "--run-id", "demo-1"])
    assert rc == 2
    assert "run id demo-1 is already taken" in capsys.readouterr().out
    assert len(calls) == 4  # rsync, harness sync, repo sync, launch on the first --on; the refused second run makes none
    assert (ws / "runs" / "demo-1.remote.json").read_text() == first


def test_two_on_launches_without_a_run_id_get_different_ids_and_keep_both_records(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    assert main([*argv, "--on", "box"]) == 0
    first = (ws / "runs" / "demo-1.remote.json").read_text()
    assert main([*argv, "--on", "box"]) == 0
    out = capsys.readouterr().out
    assert "run demo-1" in out and "run demo-2" in out
    assert (ws / "runs" / "demo-1.remote.json").read_text() == first
    assert (ws / "runs" / "demo-2.remote.json").exists()
    launch_calls = [c for c in calls if c[0] == "ssh" and "route launch epic" in c[-1]]
    assert launch_calls[1][-1].count("--run-id demo-2") == 1


def test_taken_run_names_names_each_entrys_bare_run_id(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    for name in ("demo-1.remote.json", "demo-2.log", "demo-3:t.json", "demo-4-trace"):
        (runs / name).write_text("")
    taken = set(cli._taken_run_names(runs))
    assert {"demo-1", "demo-2", "demo-3", "demo-4"} <= taken
    assert "demo-5" not in taken and "demo-10" not in taken


def test_on_dry_run_passes_the_ceilings_to_the_host_launch_command(tmp_path, capsys):
    ws, _, argv = _setup(tmp_path)
    profile = tmp_path / "profile.yaml"
    provider = _write_provider_profile(tmp_path, tier="deep", effort="high")
    profile.write_text(profile.read_text().replace("/opt/providers/acme.yaml", str(provider)))
    rc = main([*argv, "--on", "box", "--no-claim", "--dry-run", "--tier-ceiling", "standard", "--effort-ceiling", "low"])
    lines = capsys.readouterr().out.splitlines()
    launch = [line for line in lines if line.startswith("dry-run: ssh") and "route launch epic" in line]
    assert rc == 0
    assert len(launch) == 1 and "--no-claim --tier-ceiling standard --effort-ceiling low" in launch[0]


def test_on_refuses_an_operator_ceiling_a_profile_without_tiers_cannot_apply(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    profile = tmp_path / "profile.yaml"
    provider = tmp_path / "provider.yaml"
    provider.write_text("command: claude\n")
    profile.write_text(profile.read_text().replace("/opt/providers/acme.yaml", str(provider)))
    calls = []
    _fake_edge(monkeypatch, calls)
    rc = main([*argv, "--on", "box", "--tier-ceiling", "standard"])
    assert rc == 2
    assert "unset" in capsys.readouterr().out
    assert calls == []
    assert not list((ws / "runs").glob("*.ceiling.json")) and not list((ws / "runs").glob("*.pid"))


def test_on_dry_run_fits_a_ceiling_on_the_host_only_under_fit_ceilings(tmp_path, capsys):
    ws, _, argv = _setup(tmp_path)
    profile = tmp_path / "profile.yaml"
    provider = _write_provider_profile(tmp_path, tier="deep", effort="high")
    profile.write_text(profile.read_text().replace("/opt/providers/acme.yaml", str(provider)))
    lines = []
    for extra in ([], ["--fit-ceilings"]):
        assert main([*argv, "--on", "box", "--no-claim", "--dry-run", "--tier-ceiling", "standard", *extra]) == 0
        lines.append(next(x for x in capsys.readouterr().out.splitlines() if "route launch epic" in x))
    assert "--fit-ceilings" not in lines[0] and "--fit-ceilings" in lines[1]


@pytest.mark.parametrize("flag", [["--base", "main"], ["--fix-attempts", "1"]])
def test_on_refuses_an_option_the_remote_launch_would_drop(tmp_path, monkeypatch, capsys, flag):
    ws, _, argv = _setup(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    rc = main([*argv, "--on", "box", *flag])
    out = capsys.readouterr().out
    assert rc == 2
    assert f"--on does not carry {flag[0]}" in out
    assert calls == []
    assert list((ws / "runs").iterdir()) == []


def test_the_production_edge_pushes_to_the_ssh_location_from_the_workspace(tmp_path, monkeypatch, capsys):
    """No `_remote_edge` fake: subprocess.run is the fake ssh, so the real `host.ssh:path` form is what gets checked."""
    ws, remote, argv = _setup(tmp_path)
    seen = []
    real_run = subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[0] == sys.executable:  # the store's own queue commands: the board is read for real, only ssh is faked
            return real_run(cmd, **kwargs)
        seen.append((cmd, kwargs.get("cwd")))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    _no_local_process(monkeypatch)
    rc = main([*argv, "--on", "box", "--label", "lbl"])
    assert rc == 0, capsys.readouterr().out
    remote_calls = [(cmd, cwd) for cmd, cwd in seen if cmd[0] in ("rsync", "ssh")]
    assert remote_calls[0] == ([*RSYNC_BOUND, "--delete", "work/demo/", f"me@box:{remote}/work/demo/"], ws)
    ssh, cwd = remote_calls[3]  # [1] and [2] are the syncs that bring the lane host's harness and repo up to date
    assert ssh[:-1] == [*SSH_BOUND, "me@box"] and f"--initiative {remote}/work/demo" in ssh[-1] and cwd == ws
    assert json.loads((ws / "runs" / "demo-1.remote.json").read_text())["initiative"] == "demo"


def test_run_id_that_is_free_names_the_local_run(tmp_path, capsys):
    ws, _, argv = _setup(tmp_path)
    rc = main([*argv, "--run-id", "demo-9"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "run demo-9" in out
    assert _wait_for(ws / "runs" / "demo-9.pid")
    assert json.loads((ws / "runs" / "demo-9.launched.json").read_text())["initiative"] == "demo"
    assert not (ws / "runs" / "demo-9.remote.json").exists()


def test_without_the_flags_the_local_path_is_unchanged(tmp_path, capsys):
    ws, _, argv = _setup(tmp_path)
    rc = main(argv)
    assert rc == 0
    assert "run demo-1" in capsys.readouterr().out
    assert _wait_for(ws / "runs" / "demo-1.pid")
    assert (ws / "runs" / "demo-1.launched.json").exists()
    assert not (ws / "runs" / "demo-1.remote.json").exists()


def _non_claude_provider(tmp_path, env_lines="auth_env: MY_API_KEY\n"):
    """Points `_setup`'s profile at a provider file whose runner is not claude-code and which sets `env_lines`."""
    provider = tmp_path / "provider.yaml"
    provider.write_text(f"runner: other-runner\n{env_lines}")
    profile = tmp_path / "profile.yaml"
    profile.write_text(profile.read_text().replace("/opt/providers/acme.yaml", str(provider)))


def _no_claude_auth(argv):
    raise AssertionError(f"claude auth status must not run for a non-claude-code runner: {argv}")


def _host_env(monkeypatch, answers):
    """The host's `printenv NAME` as (exit code, text) by name; claude auth status is refused."""
    asked = []

    def probe(argv):
        asked.append(argv)
        return answers[argv[-1].split()[-1]]

    monkeypatch.setattr(cli, "_host_auth_output", _no_claude_auth)
    monkeypatch.setattr(cli, "_host_env_probe", probe)
    return asked


def test_on_an_unreadable_provider_profile_keeps_the_claude_auth_check(tmp_path, monkeypatch):
    ws, _, argv = _setup(tmp_path)  # /opt/providers/acme.yaml does not exist
    calls, asked = [], []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    monkeypatch.setattr(cli, "_host_auth_output", lambda a: asked.append(a) or '{"loggedIn": true}')
    assert main([*argv, "--on", "box"]) == 0
    assert asked == [ssh_argv("me@box", auth_status_argv())]


def test_on_a_non_claude_runner_checks_the_auth_env_var_and_never_asks_claude_auth(tmp_path, monkeypatch):
    ws, _, argv = _setup(tmp_path)
    _non_claude_provider(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    asked = _host_env(monkeypatch, {"MY_API_KEY": (0, "sk-1\n")})
    rc = main([*argv, "--on", "box"])
    assert rc == 0
    assert asked == [[*SSH_BOUND, "me@box", "printenv MY_API_KEY"]]
    assert [c[0] for c in calls] == ["rsync", "ssh", "ssh", "ssh"]  # push, sync the harness, sync the repo, start the lane
    assert (ws / "runs" / "demo-1.remote.json").exists()


def test_on_a_non_claude_runner_with_an_empty_auth_env_var_refuses_before_copying(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    _non_claude_provider(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    _host_env(monkeypatch, {"MY_API_KEY": (1, "")})
    rc = main([*argv, "--on", "box"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "routing: launch on box failed at auth: env vars: MY_API_KEY is not set on the host (set it there)" in out
    assert calls == []
    assert _run_files(ws) == []


def test_on_a_non_claude_runner_names_a_missing_endpoint_env_var(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    _non_claude_provider(tmp_path, "auth_env: MY_API_KEY\nendpoint_env: MY_ENDPOINT\n")
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    _host_env(monkeypatch, {"MY_API_KEY": (0, "sk-1\n"), "MY_ENDPOINT": (1, "")})
    assert main([*argv, "--on", "box"]) == 2
    assert "failed at auth: env vars: MY_ENDPOINT is not set on the host (set it there)" in capsys.readouterr().out
    assert calls == []


def test_on_a_non_claude_runner_that_cannot_reach_the_host_says_so_not_unset(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    _non_claude_provider(tmp_path)
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    _host_env(monkeypatch, {"MY_API_KEY": (255, "ssh: connect to host box port 22: Connection refused\n")})
    assert main([*argv, "--on", "box"]) == 2
    out = capsys.readouterr().out
    assert "failed at auth: env var check failed on the host: ssh: connect to host box port 22: Connection refused" in out
    assert "not set" not in out
    assert calls == [] and _run_files(ws) == []


def test_on_a_non_claude_runner_with_no_env_names_refuses_before_copying(tmp_path, monkeypatch, capsys):
    ws, _, argv = _setup(tmp_path)
    _non_claude_provider(tmp_path, "")
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    _host_env(monkeypatch, {})
    assert main([*argv, "--on", "box"]) == 2
    assert "failed at auth: no auth_env or endpoint_env configured: nothing to check on the host" in capsys.readouterr().out
    assert calls == [] and _run_files(ws) == []


@pytest.mark.parametrize(
    ("done", "expected"),
    [
        (subprocess.CompletedProcess([], 1, stdout="", stderr="Warning: Permanently added 'box'.\n"), (1, "Warning: Permanently added 'box'.\n")),
        (subprocess.CompletedProcess([], 255, stdout="", stderr="ssh: Connection refused\n"), (255, "ssh: Connection refused\n")),
        (subprocess.CompletedProcess([], 0, stdout="sk-1\n", stderr="Warning: Permanently added 'box'.\n"), (0, "sk-1\n")),
        (OSError("No such file or directory"), (127, "ssh: No such file or directory")),
    ],
)
def test_host_env_probe_is_stdout_on_success_and_stderr_otherwise(monkeypatch, done, expected):
    def fake_run(argv, **kwargs):
        if isinstance(done, OSError):
            raise done
        return done

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    assert cli._host_env_probe(["ssh", "me@box", "printenv MY_API_KEY"]) == expected


def test_parse_profile_skips_the_lane_hosts_block_and_reads_the_keys_after_it():
    text = "team: acme\nlane_hosts:\n  - name: box\n    ssh: me@box\n    workspace_dir: /srv\nassume: b\n"
    assert route.parse_profile(text) == {"team": "acme", "assume": "b"}


LOCAL = socket.gethostname()


def _decompose_mode(tmp_path, local_capacity, box_capacity):
    """`_setup` with the team cartridge on `local_lanes: decompose` and a hosts table of this machine and the lane host `box`."""
    ws, remote, argv = _setup(tmp_path)
    (tmp_path / "cartridges" / "acme" / "cartridge.yaml").write_text("team: acme\npolicy:\n  dispatch:\n    local_lanes: decompose\n")
    beat = datetime.datetime.now(datetime.UTC).isoformat()
    conn = sqlite3.connect(ws / "runs" / "cox.db")
    conn.execute("CREATE TABLE hosts (name TEXT, ssh TEXT, capacity INTEGER, state TEXT, beat_at TEXT, versions_json TEXT)")
    conn.execute("INSERT INTO hosts VALUES (?, ?, ?, 'active', ?, '{}')", (LOCAL, LOCAL, local_capacity, beat))
    conn.execute("INSERT INTO hosts VALUES ('box', 'me@box', ?, 'active', ?, ?)", (box_capacity, beat, json.dumps({"workspace_dir": str(remote)})))
    conn.commit()
    conn.close()
    return ws, argv


def test_an_epic_under_decompose_mode_is_placed_on_the_lane_host_though_local_has_room(tmp_path, monkeypatch, capsys):
    ws, argv = _decompose_mode(tmp_path, local_capacity=5, box_capacity=1)
    monkeypatch.setattr(cli, "_toolchain_refusal", lambda *a, **k: None)
    _fake_edge(monkeypatch, [])
    _no_local_process(monkeypatch)
    rc = main(argv)
    out = capsys.readouterr().out
    assert rc == 0 and "placed on box (0/1)" in out
    assert "demo-1.remote.json" in _run_files(ws)


def test_an_epic_under_decompose_mode_with_the_lane_host_full_is_refused_not_run_here(tmp_path, monkeypatch, capsys):
    ws, argv = _decompose_mode(tmp_path, local_capacity=5, box_capacity=1)
    monkeypatch.setattr(cli, "_toolchain_refusal", lambda *a, **k: None)
    monkeypatch.setattr(run_store, "live_lanes", lambda runs_dir, now: [run_store.Lane("r1", "box", "2026-11-06T00:00:00+00:00", "2026-11-06T00:00:00+00:00")])
    calls = []
    _fake_edge(monkeypatch, calls)
    _no_local_process(monkeypatch)
    rc = main(argv)
    out = capsys.readouterr().out
    assert rc == 2 and "routing: no host has room" in out
    assert "box 1/1" in out and f"{LOCAL} 0/5  (decompose only)" in out
    assert "placed on" not in out and calls == [] and not any(n.endswith(".remote.json") for n in _run_files(ws))


def test_local_still_places_an_epic_on_this_machine_under_decompose_mode(tmp_path, monkeypatch, capsys):
    ws, argv = _decompose_mode(tmp_path, local_capacity=2, box_capacity=1)
    calls = []
    _fake_edge(monkeypatch, calls)
    assert main([*argv, "--local", "--dry-run"]) == 0
    assert f"placed on {LOCAL} (0/2)" in capsys.readouterr().out
    assert calls == []


def test_a_decompose_graph_under_decompose_mode_may_still_place_locally(tmp_path, monkeypatch, capsys):
    ws, argv = _decompose_mode(tmp_path, local_capacity=2, box_capacity=1)
    monkeypatch.setattr(run_store, "live_lanes", lambda runs_dir, now: [run_store.Lane("r1", "box", "2026-11-06T00:00:00+00:00", "2026-11-06T00:00:00+00:00")])
    idea = ws / "work" / "intake" / "idea1.md"
    idea.parent.mkdir(parents=True)
    idea.write_text(f"---\ntitle: Idea\nrepo: {argv[argv.index('--repo') + 1]}\n---\n\nBody\n")
    profile = argv[argv.index("--profile") + 1]
    monkeypatch.setattr(cli, "_toolchain_refusal", lambda *a, **k: None)
    calls = []
    _fake_edge(monkeypatch, calls)
    decompose = ["route", "launch", "decompose", "--profile", profile, "--idea", str(idea), "--initiative-id", "demo2", "--label", "lbl"]
    assert main([*decompose, "--dry-run"]) == 0
    assert f"placed on {LOCAL} (0/2)" in capsys.readouterr().out
    assert calls == []
