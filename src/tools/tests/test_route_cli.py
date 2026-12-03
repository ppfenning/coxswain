import datetime
import json
import os
import sqlite3
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
import yaml
from test_run_store import ROW, leases_table, store

from agent_tools import checkout as checkout_module
from agent_tools import cli, leader, pacing, route, run_store, store_cli, usage_window
from agent_tools.chair_exec import argv_for
from agent_tools.cli import _LAUNCH_STARTED_MARKER, _idea_is_text, _wait_for_exit, main
from agent_tools.pacing import Window

# Fixed in the past so `_usage_assessment`'s own `datetime.now(UTC)` always
# falls after `_USAGE_END`, pinning `elapsed_fraction` regardless of when the
# test runs (same trick as tests/test_usage_assess_cli.py).
_USAGE_START = datetime.datetime(2020, 1, 1, 0, 0, 0, tzinfo=datetime.UTC)
_USAGE_END = datetime.datetime(2020, 1, 1, 10, 0, 0, tzinfo=datetime.UTC)


def _unmeasured_window(*_a, **_k) -> Window:
    return Window(start=_USAGE_START, end=_USAGE_END, spent_usd=0.0, ceiling_usd=None,
                  burn_usd_per_hour=0.0, runs_in_flight=0)


@pytest.fixture(autouse=True)
def _no_gh_sync_on_file(monkeypatch):
    """`route file` syncs each item it writes; nothing in this file may reach a real `gh`."""
    monkeypatch.setattr("agent_tools.cli._sync_filed_items", lambda *_a, **_k: None)


@pytest.fixture(autouse=True)
def _stub_usage_gather(monkeypatch):
    """Every route context/launch test in this file crosses `_usage_assessment`;
    stub the gatherer to an unmeasured window so no test shells out to `npx
    ccusage`. A test that wants a different verdict re-patches `gather` itself."""
    monkeypatch.setattr(usage_window, "gather", _unmeasured_window)


def test_context_text_with_no_profile_mentions_no_profile(tmp_path, capsys):
    missing = tmp_path / "no-such-profile.yaml"
    rc = main(["route", "context", "--profile", str(missing)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "no profile" in out
    assert out.count("\n") == 1  # one line, no counts


def test_context_json_with_no_profile_has_reason_and_empty_lists(tmp_path, capsys):
    missing = tmp_path / "no-such-profile.yaml"
    rc = main(["route", "context", "--profile", str(missing), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert "no profile" in doc["reason"]
    assert doc["intake"] == [] and doc["runs"] == [] and doc["initiatives"] == []
    assert doc["team"] is None


def test_context_text_with_profile_missing_workspace_dir_has_reason_on_first_line(tmp_path, capsys):
    profile = tmp_path / "profile.yaml"
    profile.write_text("team: acme\n")
    rc = main(["route", "context", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    first_line = out.splitlines()[0]
    assert "workspace_dir not set in profile" in first_line


def test_context_json_with_profile_missing_workspace_dir_has_reason_and_empty_lists(tmp_path, capsys):
    profile = tmp_path / "profile.yaml"
    profile.write_text("team: acme\n")
    rc = main(["route", "context", "--profile", str(profile), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert doc["reason"] == "workspace_dir not set in profile"
    assert doc["intake"] == [] and doc["runs"] == [] and doc["initiatives"] == []
    assert doc["team"] == "acme"


def _write_workspace(tmp_path):
    ws = tmp_path / "workspace"
    (ws / "intake").mkdir(parents=True)
    (ws / "runs").mkdir(parents=True)
    (ws / "work" / "demo" / "1-build").mkdir(parents=True)
    (ws / "intake" / "one.md").write_text("---\nid: i1\ntitle: Do the thing\n---\n\nBody\n")
    (ws / "runs" / "run1.pid").write_text(str(os.getpid()))
    (ws / "runs" / "run2.pid").write_text("garbage")
    (ws / "work" / "demo" / "1-build" / "task.md").write_text("---\nstate: ready\n---\n\nDo the task\n")
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: acme\nworkspace_dir: {ws}\n")
    return profile


def test_context_json_with_full_profile_lists_initiative_and_runs(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    rc = main(["route", "context", "--profile", str(profile), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert doc["initiatives"] == [{"id": "demo", "phase": "1-build", "ready": 1}]
    runs = {row["id"]: row for row in doc["runs"]}
    assert len(runs) == 2
    assert runs["run1"]["pid"] == os.getpid() and runs["run1"]["alive"] is True
    assert runs["run2"]["pid"] is None and runs["run2"]["alive"] is False
    assert doc["intake"] == {
        "queued": [
            {"id": "i1", "title": "Do the thing", "initiative": None, "done": False, "path": "intake/one.md",
             "after": [], "held": False, "stage": "ready", "priority": 0, "epic": "", "target_release": "", "repo": ""}
        ],
        "decomposed": [],
        "landed": [],
    }


def test_context_reports_an_unknown_state_as_a_problem_under_its_initiative(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "work" / "demo" / "1-build" / "task.md").write_text("---\nstate: superseded\n---\n\nDo the task\n")
    rc = main(["route", "context", "--profile", str(profile), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert doc["initiatives"] == [{"id": "demo", "phase": None, "ready": 0}]
    assert doc["problems"] == ["demo: 1-build/task.md: unknown state 'superseded'"]

    rc = main(["route", "context", "--profile", str(profile)])
    out = capsys.readouterr().out
    lines = out.splitlines()
    ready_line = next(i for i, line in enumerate(lines) if line.startswith("ready:"))
    assert lines[ready_line] == "ready: demo (unlaunchable)"
    assert lines[ready_line + 1] == "problem: demo: 1-build/task.md: unknown state 'superseded'"


def test_status_json_without_an_intake_dir_still_carries_problems(tmp_path, capsys):
    """The validator's finding on run 1: the bare-rows branch dropped the problem list."""
    profile = _write_workspace(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "work" / "demo" / "1-build" / "task.md").write_text("---\nstate: superseded\n---\n\nDo the task\n")
    rc = main(["route", "status", "--profile", str(profile), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert isinstance(doc["runs"], list)
    assert doc["problems"] == ["demo: 1-build/task.md: unknown state 'superseded'"]


def test_context_carries_the_heartbeat_of_a_run_holding_its_lease_and_none_for_the_rest(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    leases_table(tmp_path / "workspace" / "runs", ("runs:run1", "run1", "2999-01-01T00:00:00Z", "2026-09-25T05:59:48Z"), ("runs:run2", "run1", "2999-01-01T00:00:00Z", "2026-09-25T05:59:48Z"))
    assert main(["route", "context", "--profile", str(profile), "--json"]) == 0
    runs = {row["id"]: row for row in json.loads(capsys.readouterr().out)["runs"]}
    assert runs["run1"]["heartbeat"] == "2026-09-25T05:59:48Z"
    assert runs["run2"]["heartbeat"] is None
    assert main(["route", "context", "--profile", str(profile)]) == 0
    lanes = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("lanes:"))
    assert "run1 (since " in lanes and ", heartbeat " in lanes and "pid" not in lanes


def _efficiency_line(capsys):
    return next((l for l in capsys.readouterr().out.splitlines() if l.startswith("efficiency:")), None)


def _today_and_calls(*calls):
    ts = datetime.datetime.now(datetime.UTC).isoformat()
    return ts, [{**ROW, "call_id": f"c{i}", "ts": ts, **call} for i, call in enumerate(calls)]


def _landed(ts, run, task):
    return json.dumps({"ts": ts, "run": run, "task": task, "steps_reached": ["mark_done"], "exit": 0, "pr": None})


def test_context_prints_todays_spend_lands_and_first_try_rate_after_lanes(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    runs = tmp_path / "workspace" / "runs"
    # Ids as the harness writes them: land.jsonl names the bare ticket, node_calls a truncated `run:phase:ticket` composite.
    ts, calls = _today_and_calls(
        {"cost_usd": 1.5, "role": "build", "task_id": "epic-x-5:seams:seams-t"},
        {"cost_usd": 1.5, "role": "build", "task_id": "epic-x-5:wires:wires-t"},
        {"cost_usd": 3.0, "role": "build", "task_id": "epic-x-5:wires:wires-t"},
    )
    store(runs, *calls)
    lines = [_landed(ts, "epic-x-5", "seams-task"), "not json", _landed(ts, "epic-x-5", "wires-task"), _landed(ts, "epic-x-5", "loose-task")]
    (runs / "land.jsonl").write_text("\n".join(lines) + "\n")
    assert main(["route", "context", "--profile", str(profile)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[out.index(next(l for l in out if l.startswith("lanes:"))) + 1] == (
        "efficiency: today $6.00 for 3 completions ($2.00 per completion), first-try 50% of 2 measured"
    )


def test_efficiency_figures_keep_per_landed_as_an_alias_of_cost_per_completion(tmp_path):
    ts, calls = _today_and_calls({"cost_usd": 3.0, "role": "build", "task_id": "epic-x-5:seams:seams-t"})
    store(tmp_path, *calls)
    (tmp_path / "land.jsonl").write_text(_landed(ts, "epic-x-5", "seams-task") + "\n")
    figures = cli._efficiency_figures(tmp_path, ts)
    assert figures["cost_per_completion"] == 3.0 and figures["per_landed"] == figures["cost_per_completion"]
    assert figures["completions"] == figures["landed"] == 1


def test_todays_completions_count_tasks_merged_today_as_the_spend_windows_do(tmp_path):
    # Two tasks of a run still in flight merged into their PR branch today and nothing landed: the land log is empty,
    # so `landed` is 0, and `completions` counts both, the way the feed's spend_split windows count them.
    ts, calls = _today_and_calls({"cost_usd": 3.0, "role": "build", "task_id": "epic-x-5:seams:seams-t"})
    store(tmp_path, *calls)
    conn = sqlite3.connect(tmp_path / "cox.db")
    conn.execute("CREATE TABLE task_records (run_id TEXT, phase_id TEXT, task_id TEXT, record_json TEXT, updated_at TEXT)")
    merged = json.dumps({"status": "approved", "merged": True, "merged_commit": "abc"})
    for task in ("seams-task", "wires-task"):
        conn.execute("INSERT INTO task_records VALUES ('epic-x-5', 'p1', ?, ?, ?)", (task, merged, ts))
    conn.commit()
    conn.close()
    figures = cli._efficiency_figures(tmp_path, ts)
    assert (figures["landed"], figures["completions"]) == (0, 2)
    assert figures["cost_per_completion"] == 1.5 and figures["per_landed"] == figures["cost_per_completion"]


def test_context_does_not_hand_a_ticket_the_builds_of_a_ticket_whose_name_it_extends(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    runs = tmp_path / "workspace" / "runs"
    ts, calls = _today_and_calls(
        {"cost_usd": 1.0, "role": "build", "task_id": "epic-x-5:seams:seams-task"},
        {"cost_usd": 1.0, "role": "build", "task_id": "epic-x-5:seams:seams-task-two"},
        {"cost_usd": 1.0, "role": "build", "task_id": "epic-x-5:seams:seams-task-two"},
    )
    store(runs, *calls)
    (runs / "land.jsonl").write_text("\n".join([_landed(ts, "epic-x-5", "seams-task"), _landed(ts, "epic-x-5", "seams-task-two")]) + "\n")
    assert main(["route", "context", "--profile", str(profile)]) == 0
    assert _efficiency_line(capsys) == "efficiency: today $3.00 for 2 completions ($1.50 per completion), first-try 0% of 1 measured"


def test_context_says_nothing_completed_yet_when_the_store_has_spend_and_no_lands(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    store(tmp_path / "workspace" / "runs", *_today_and_calls({"cost_usd": 0.5})[1])
    assert main(["route", "context", "--profile", str(profile)]) == 0
    assert _efficiency_line(capsys) == "efficiency: today $0.50, nothing completed yet"


def test_context_prints_no_efficiency_line_with_no_store(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    assert main(["route", "context", "--profile", str(profile)]) == 0
    assert _efficiency_line(capsys) is None


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), ValueError("bad cost"), TypeError("bad row")])
def test_context_prints_no_efficiency_line_and_still_the_docket_when_the_store_errors(tmp_path, capsys, monkeypatch, error):
    profile = _write_workspace(tmp_path)

    def broken(*_a, **_k):
        raise error

    monkeypatch.setattr(run_store, "cost_since", broken)
    assert main(["route", "context", "--profile", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "efficiency:" not in out and "lanes: 1 busy" in out


def test_context_text_with_full_profile_lists_initiative_and_runs(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    rc = main(["route", "context", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "demo" in out
    assert "intake: 1 queued, 0 decomposed, 0 landed" in out
    assert "lanes: 1 busy" in out
    assert "run1" in out and "run2" not in out


def test_context_text_with_full_profile_ends_with_the_usage_reason_line(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    rc = main(["route", "context", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.splitlines()[-1] == "usage: window is unmeasured: no usable ceiling_usd; reporting pace only"


def test_context_text_with_full_profile_prints_the_resolved_gate_level(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    rc = main(["route", "context", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.splitlines()[-2] == "gate: ticket"


def test_context_json_with_full_profile_carries_the_same_usage_reason(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    rc = main(["route", "context", "--profile", str(profile), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert doc["usage"] == "window is unmeasured: no usable ceiling_usd; reporting pace only"


def test_context_threads_the_profiles_spend_window_ceiling_into_gather(tmp_path, monkeypatch, capsys):
    """`_stub_usage_gather` above is replaced here, per its own docstring, so
    this test can see what `ceiling_usd` the profile's `spend:` block
    actually reaches `gather` with, rather than the block being read at all."""
    profile = _write_workspace(tmp_path)
    profile.write_text(profile.read_text() + "spend:\n  window_ceiling_usd: 42\n")
    captured = {}

    def fake_gather(runs_dir, now, ceiling_usd=None, usage=None):
        captured["ceiling_usd"] = ceiling_usd
        return _unmeasured_window(runs_dir, now)

    monkeypatch.setattr(usage_window, "gather", fake_gather)
    rc = main(["route", "context", "--profile", str(profile)])
    assert rc == 0
    assert captured["ceiling_usd"] == 42.0


def test_context_with_work_item_missing_frontmatter_still_exits_zero_and_not_ready(tmp_path, capsys):
    profile = _write_workspace(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "work" / "demo" / "1-build" / "task.md").write_text("Just some task notes, no frontmatter at all.\n")
    rc = main(["route", "context", "--profile", str(profile), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert doc["initiatives"] == []


_LOG_RUN3 = """
  quarantined task: c — timeout
  reused d from run-9 (approved patch, no model call)
epic run-3: 1 phase(s) complete, 0 partial, 1 blocked, 1 task(s) quarantined, 0 stack(s) rebased
  usage   : 3 node call(s), 12 turns, $0.40
"""


def _write_runs_workspace(tmp_path):
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "runs" / "run1.pid").write_text(str(os.getpid()))  # alive: the test process itself
    (ws / "runs" / "run2.pid").write_text("999999999")  # dead: pattern from test_epic_and_cli.py
    (ws / "runs" / "run3.log").write_text(_LOG_RUN3)  # no pidfile at all
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: acme\nworkspace_dir: {ws}\n")
    return profile, ws


def _mtime_utc(path):
    # Independent of agent_tools.cli._mtime_iso: reimplemented here so a bug
    # in that function (say, local time instead of UTC) shows up as a
    # mismatch instead of passing on both sides of the same helper.
    import datetime

    return datetime.datetime.fromtimestamp(path.stat().st_mtime, tz=datetime.UTC).isoformat()


def _expected_status_rows(ws):
    from agent_tools import epic

    entries = [
        {"id": "run1", "pid": os.getpid(), "alive": True,
         "started": _mtime_utc(ws / "runs" / "run1.pid"), **epic.summarize_log("")},
        {"id": "run2", "pid": 999999999, "alive": False,
         "started": _mtime_utc(ws / "runs" / "run2.pid"), **epic.summarize_log("")},
        {"id": "run3", "pid": None, "alive": False, "started": None, **epic.summarize_log(_LOG_RUN3)},
    ]
    return [{**row, "host": None, "remote": False} for row in route.status_rows(entries)]


def test_status_text_no_profile_exits_2_and_names_the_path(tmp_path, capsys):
    missing = tmp_path / "no-such-profile.yaml"
    rc = main(["route", "status", "--profile", str(missing)])
    out = capsys.readouterr().out
    assert rc == 2
    assert str(missing) in out


def test_status_json_no_profile_exits_2_and_names_the_path(tmp_path, capsys):
    missing = tmp_path / "no-such-profile.yaml"
    rc = main(["route", "status", "--profile", str(missing), "--json"])
    out = capsys.readouterr().out
    assert rc == 2
    assert str(missing) in out


def test_status_json_with_profile_matches_status_rows(tmp_path, capsys):
    profile, ws = _write_runs_workspace(tmp_path)
    rc = main(["route", "status", "--profile", str(profile), "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert rows == _expected_status_rows(ws)


def _decompose_profile(tmp_path):
    profile = _write_workspace(tmp_path)
    cartridges = tmp_path / "cartridges"
    (cartridges / "acme").mkdir(parents=True)
    (cartridges / "acme" / "cartridge.yaml").write_text("policy:\n  dispatch:\n    local_lanes: decompose\n")
    profile.write_text(profile.read_text() + f"cartridges_dir: {cartridges}\n")
    return profile


def _host_rows(*names):
    return [{"name": n, "state": "active", "beat_at": None} for n in names]


def _chair_lines(out):
    return [line for line in out.splitlines() if line.startswith("chair machine")]


def test_status_text_names_the_chair_machine_orchestrating_on_a_three_host_table(tmp_path, capsys, monkeypatch):
    profile = _decompose_profile(tmp_path)
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "host-a")
    monkeypatch.setattr(cli.run_store, "hosts", lambda runs_dir: _host_rows("host-a", "host-b", "host-c"))
    rc = main(["route", "status", "--profile", str(profile)])
    assert rc == 0
    assert _chair_lines(capsys.readouterr().out) == ["chair machine host-a: orchestrating"]


def test_status_text_names_the_chair_machine_building_on_a_one_host_table(tmp_path, capsys, monkeypatch):
    profile = _decompose_profile(tmp_path)
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "host-a")
    monkeypatch.setattr(cli.run_store, "hosts", lambda runs_dir: _host_rows("host-a"))
    rc = main(["route", "status", "--profile", str(profile)])
    assert rc == 0
    assert _chair_lines(capsys.readouterr().out) == ["chair machine host-a: building"]


def test_status_text_leaves_the_chair_line_out_when_the_hosts_read_fails(tmp_path, capsys, monkeypatch):
    profile = _decompose_profile(tmp_path)

    def boom(runs_dir):
        raise OSError("store gone")

    monkeypatch.setattr(cli.run_store, "hosts", boom)
    rc = main(["route", "status", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert _chair_lines(out) == [] and "status unavailable" not in out


def test_status_text_leaves_the_chair_line_out_for_an_empty_hosts_table(tmp_path, capsys, monkeypatch):
    profile = _decompose_profile(tmp_path)
    monkeypatch.setattr(cli.run_store, "hosts", lambda runs_dir: [])
    rc = main(["route", "status", "--profile", str(profile)])
    assert rc == 0
    assert _chair_lines(capsys.readouterr().out) == []


def test_status_json_carries_no_chair_line(tmp_path, capsys, monkeypatch):
    profile = _decompose_profile(tmp_path)
    monkeypatch.setattr(cli.run_store, "hosts", lambda runs_dir: _host_rows("host-a", "host-b"))
    main(["route", "status", "--profile", str(profile), "--json"])
    assert "chair machine" not in capsys.readouterr().out


def test_status_json_with_an_intake_dir_carries_runs_and_intake_groups(tmp_path, capsys):
    profile, ws = _write_runs_workspace(tmp_path)
    (ws / "intake").mkdir()
    (ws / "intake" / "2026-09-01-q.md").write_text("---\nid: q\ntitle: Q\n---\n\nBody.\n")
    rc = main(["route", "status", "--profile", str(profile), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert doc["runs"] == _expected_status_rows(ws)
    assert doc["intake"] == {
        "queued": [
            {"id": "q", "title": "Q", "initiative": None, "done": False, "path": "intake/2026-09-01-q.md",
             "after": [], "held": False, "stage": "ready", "priority": 0, "epic": "", "target_release": "", "repo": ""}
        ],
        "decomposed": [],
        "landed": [],
    }


def test_status_text_hides_the_old_no_pidfile_run_and_says_so(tmp_path, capsys):
    profile, ws = _write_runs_workspace(tmp_path)
    rc = main(["route", "status", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == route.render_status(_expected_status_rows(ws)[:2], gate_level="ticket", hidden=1) + "\n"
    assert out.splitlines()[2] == "(1 older runs hidden; --all shows every run)"


def test_status_text_all_lists_alive_dead_and_no_pidfile_runs(tmp_path, capsys):
    profile, ws = _write_runs_workspace(tmp_path)
    rc = main(["route", "status", "--profile", str(profile), "--all"])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == route.render_status(_expected_status_rows(ws), gate_level="ticket") + "\n"
    assert "hidden" not in out


def test_status_json_returns_every_row_without_all(tmp_path, capsys):
    profile, ws = _write_runs_workspace(tmp_path)
    rc = main(["route", "status", "--profile", str(profile), "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert [r["id"] for r in rows] == ["run1", "run2", "run3"]


def test_status_text_and_json_carry_the_short_id_of_a_run_slug(tmp_path, capsys, monkeypatch):
    profile, ws = _write_runs_workspace(tmp_path)
    (ws / "runs" / "my-slug-3.pid").write_text(str(os.getpid()))
    monkeypatch.setattr(run_store, "initiative_short_ids", lambda _runs_dir: {"my-slug": "I412"})

    assert main(["route", "status", "--profile", str(profile), "--all"]) == 0
    assert "my-slug-3 [I412]" in capsys.readouterr().out

    assert main(["route", "status", "--profile", str(profile), "--json"]) == 0
    short_ids = {row["id"]: row["short_id"] for row in json.loads(capsys.readouterr().out)}
    assert short_ids == {"my-slug-3": "I412", "run1": None, "run2": None, "run3": None}


def test_status_json_treats_pid_zero_as_not_alive_and_survives_an_oversized_pidfile(tmp_path, capsys):
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "runs" / "run-zero.pid").write_text("0")  # pid 0 signals the whole process group, not a run
    (ws / "runs" / "run-huge.pid").write_text("9" * 40)  # too big for os.kill's pid_t
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: acme\nworkspace_dir: {ws}\n")
    rc = main(["route", "status", "--profile", str(profile), "--json"])
    rows = {row["id"]: row for row in json.loads(capsys.readouterr().out)}
    assert rc == 0
    assert rows["run-zero"]["pid"] == 0 and rows["run-zero"]["state"] == "exited"
    assert rows["run-huge"]["state"] == "exited"


_BEAT = "2026-09-25T11:59:48Z"
_LIVE = "2999-01-01T00:00:00Z"  # `epic.run_live` reads the real clock, so a live lease must outlast it


def _shared_store(runs_dir, *leases, runs=(("far-1", "host-b"),), host_column=True):
    """A store as a shared backend holds it: run rows, and lease rows of (name, holder, expires_at, heartbeat_at)."""
    conn = sqlite3.connect(runs_dir / "cox.db")
    conn.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, launched_at TEXT, host TEXT)")
    conn.executemany("INSERT INTO runs VALUES (?, '2026-09-25T10:40:00Z', ?)", runs)
    if not host_column:
        conn.execute("ALTER TABLE runs DROP COLUMN host")
    conn.commit()
    conn.close()
    leases_table(runs_dir, *leases)


def _remote_lane_text():
    since = datetime.datetime.fromisoformat("2026-09-25T10:40:00Z").astimezone().strftime("%H:%M")
    return f"far-1 (on host-b, since {since}, heartbeat 12s ago)"


@pytest.fixture
def pinned_now(monkeypatch):
    """The wall clock beneath `cli._now_iso`, frozen at 12:00:00.5 UTC. A lease time is text, so only a `now` with no fraction and a `Z` suffix compares right against it."""

    class Frozen(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 25, 12, 0, 0, 500000, tzinfo=tz)

    monkeypatch.setattr("agent_tools.cli.datetime", types.SimpleNamespace(**{**vars(datetime), "datetime": Frozen}))


def test_the_docket_lists_a_live_lease_with_no_local_pidfile_as_a_remote_lane(tmp_path, capsys, pinned_now):
    profile = _write_workspace(tmp_path)
    _shared_store(tmp_path / "workspace" / "runs", ("runs:far", "far-1", _LIVE, _BEAT))
    assert main(["route", "context", "--profile", str(profile)]) == 0
    lanes = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("lanes:"))
    assert lanes.endswith(f", {_remote_lane_text()}") and lanes.startswith("lanes: 2 busy")
    assert main(["route", "context", "--profile", str(profile), "--json"]) == 0
    runs = {row["id"]: row for row in json.loads(capsys.readouterr().out)["runs"]}
    assert (runs["far-1"]["host"], runs["far-1"]["remote"], runs["far-1"]["pid"]) == ("host-b", True, None)
    assert (runs["run1"]["host"], runs["run1"]["remote"]) == (None, False)


def test_status_lists_a_live_lease_with_no_local_pidfile_as_a_remote_lane(tmp_path, capsys, pinned_now):
    profile = _write_workspace(tmp_path)
    _shared_store(tmp_path / "workspace" / "runs", ("runs:far", "far-1", _LIVE, _BEAT))
    assert main(["route", "status", "--profile", str(profile)]) == 0
    assert f"far-1: alive {_remote_lane_text().removeprefix('far-1 ')}" in capsys.readouterr().out.splitlines()
    assert main(["route", "status", "--profile", str(profile), "--json"]) == 0
    rows = {row["id"]: row for row in json.loads(capsys.readouterr().out)["runs"]}
    assert (rows["far-1"]["host"], rows["far-1"]["remote"], rows["far-1"]["state"]) == ("host-b", True, "alive")
    assert (rows["run1"]["host"], rows["run1"]["remote"]) == (None, False)


def test_a_run_with_a_local_pidfile_and_a_live_lease_shows_once_as_local(tmp_path, capsys, pinned_now):
    profile = _write_workspace(tmp_path)
    _shared_store(tmp_path / "workspace" / "runs", ("runs:run1", "run1", _LIVE, _BEAT), runs=(("run1", "host-b"),))
    assert main(["route", "context", "--profile", str(profile), "--json"]) == 0
    runs = [row for row in json.loads(capsys.readouterr().out)["runs"] if row["id"] == "run1"]
    assert [(row["host"], row["remote"], row["pid"]) for row in runs] == [(None, False, os.getpid())]
    assert main(["route", "status", "--profile", str(profile), "--json"]) == 0
    rows = [row for row in json.loads(capsys.readouterr().out)["runs"] if row["id"] == "run1"]
    assert [(row["host"], row["remote"], row["state"]) for row in rows] == [(None, False, "alive")]
    assert main(["route", "context", "--profile", str(profile)]) == 0
    lanes = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("lanes:"))
    assert lanes.count("run1 (") == 1 and "on host-b" not in lanes


def test_a_lease_that_expired_a_second_ago_is_not_listed(tmp_path, capsys, pinned_now):
    """At 12:00:00.5Z the lease that ended at 11:59:59Z and the one that ended at 12:00:00Z are both gone; only the one ending at 12:00:01Z is live."""
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: acme\nworkspace_dir: {ws}\n")
    _shared_store(
        ws / "runs",
        ("runs:old", "old-1", "2026-09-25T11:59:59Z", _BEAT),
        ("runs:edge", "edge-1", "2026-09-25T12:00:00Z", _BEAT),
        ("runs:live", "live-1", "2026-09-25T12:00:01Z", _BEAT),
        runs=(("old-1", "host-b"), ("edge-1", "host-b"), ("live-1", "host-b")),
    )
    assert main(["route", "status", "--profile", str(profile), "--json"]) == 0
    assert [row["id"] for row in json.loads(capsys.readouterr().out)] == ["live-1"]


def test_on_a_sqlite_store_holding_only_local_leases_the_output_is_the_local_only_output(tmp_path, capsys, monkeypatch, pinned_now):
    profile, ws = _write_runs_workspace(tmp_path)
    _shared_store(ws / "runs", ("runs:run1", "run1", _LIVE, _BEAT), runs=(("run1", None),), host_column=False)
    argvs = (["route", "context", "--profile", str(profile)], ["route", "status", "--profile", str(profile), "--all"], ["route", "status", "--profile", str(profile), "--json"])

    def outputs():
        result = []
        for argv in argvs:
            assert main(argv) == 0
            result.append(capsys.readouterr().out)
        return result

    with monkeypatch.context() as local_only:
        local_only.setattr(run_store, "live_lanes", lambda *_a: [])
        expected = outputs()
    docket, status_text, status_json = actual = outputs()
    assert actual == expected
    since = datetime.datetime.fromtimestamp((ws / "runs" / "run1.pid").stat().st_mtime, datetime.UTC).astimezone().strftime("%H:%M")
    assert f"lanes: 1 busy — run1 (since {since}, heartbeat 12s ago)" in docket.splitlines()
    assert status_text.splitlines()[:2] == [
        f"run1: alive (pid {os.getpid()}, started {_mtime_utc(ws / 'runs' / 'run1.pid')})",
        f"run2: exited (pid 999999999, started {_mtime_utc(ws / 'runs' / 'run2.pid')})",
    ]
    assert status_text.splitlines()[2:] == [
        "run3: no pidfile quarantined task: c — timeout reused d from run-9 (approved patch, no model call)"
        " epic run-3: 1 phase(s) complete, 0 partial, 1 blocked, 1 task(s) quarantined, 0 stack(s) rebased"
        " usage   : 3 node call(s), 12 turns, $0.40",
        "gate: ticket",
    ]
    rows = json.loads(status_json)
    assert [(row["host"], row["remote"]) for row in rows] == [(None, False)] * 3
    assert rows == _expected_status_rows(ws)


def _widget(tmp_path):
    """A repo folder `route file` accepts: it holds a `.git` directory."""
    repo = tmp_path / "repos" / "widget"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    return str(repo)


def _write_file_profile(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    profile = tmp_path / "profile.yaml"
    (tmp_path / "cartridges" / "acme").mkdir(parents=True)
    (tmp_path / "cartridges" / "acme" / "cartridge.yaml").write_text("team: acme\n")
    profile.write_text(
        "team: acme\n"
        f"workspace_dir: {ws}\n"
        "harness_dir: /opt/coxswain-graphs\n"
        f"cartridges_dir: {tmp_path / 'cartridges'}\n"
        "provider_profile: /opt/providers/acme.yaml\n"
    )
    return profile, ws


def test_file_writes_initiative_files_at_expected_paths(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    rc = main(["route", "file", "--profile", str(profile), "--repo", _widget(tmp_path), "--title", "Fix the thing"])
    out = capsys.readouterr().out
    assert rc == 0
    expected = route.initiative_files("Fix the thing", "", _widget(tmp_path))
    for rel, text in expected.items():
        assert (ws / rel).read_text(encoding="utf-8") == text
        assert str(ws / rel) in out


def test_file_intake_writes_the_intake_file_with_todays_date(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    expected_date = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")
    rc = main(["route", "file", "--profile", str(profile), "--repo", _widget(tmp_path), "--title", "Fix the thing", "--intake"])
    out = capsys.readouterr().out
    assert rc == 0
    written = list((ws / "intake").glob("*.md"))
    assert len(written) == 1
    assert written[0].name.startswith(expected_date)
    expected = route.intake_file("Fix the thing", "", _widget(tmp_path), expected_date, stage="draft")
    [(rel, text)] = expected.items()
    assert (ws / rel).read_text(encoding="utf-8") == text
    assert str(ws / rel) in out


def test_file_refuses_an_existing_path_collision(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    slug = route.slugify("Fix the thing")
    target = ws / "work" / slug / "initiative.md"
    target.parent.mkdir(parents=True)
    target.write_text("already here\n")
    rc = main(["route", "file", "--profile", str(profile), "--repo", _widget(tmp_path), "--title", "Fix the thing"])
    out = capsys.readouterr().out
    assert rc == 2
    assert str(target) in out
    assert target.read_text() == "already here\n"


def test_file_refuses_a_missing_profile(tmp_path, capsys):
    missing = tmp_path / "no-such-profile.yaml"
    rc = main(["route", "file", "--profile", str(missing), "--repo", "/repos/widget", "--title", "Fix the thing"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "no profile" in out


def test_file_from_intake_links_both_ways_retires_the_file_and_status_reports_decomposed(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    (ws / "intake").mkdir()
    intake_path = ws / "intake" / "2026-09-01-fix-thing.md"
    intake_path.write_text(f"---\nid: fix-thing\ntitle: Fix the thing\nrepo: {_widget(tmp_path)}\n---\n\nDo it.\n")
    rc = main(["route", "file", "--profile", str(profile), "--from-intake", str(intake_path)])
    capsys.readouterr()
    assert rc == 0
    assert not intake_path.exists()
    done_path = ws / "intake" / "done" / "2026-09-01-fix-thing.md"
    assert done_path.exists()
    assert route.parse_frontmatter(done_path.read_text())[0]["initiative"] == route.slugify("Fix the thing")
    slug = route.slugify("Fix the thing")
    initiative_text = (ws / "work" / slug / "initiative.md").read_text()
    assert route.parse_frontmatter(initiative_text)[0]["intake"] == "intake/2026-09-01-fix-thing.md"
    rc = main(["route", "status", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "intake decomposed: 1" in out


def test_file_from_intake_writes_surfaces_from_real_backticked_files_under_repo(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    repo = tmp_path / "repos" / "widget"
    (repo / "agent_tools").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / "tests").mkdir()
    (repo / "agent_tools" / "schema.py").write_text("x")
    (repo / "tests" / "test_release.py").write_text("x")
    (ws / "intake").mkdir()
    intake_path = ws / "intake" / "2026-09-01-fix-thing.md"
    intake_path.write_text(
        f"---\nid: fix-thing\ntitle: Fix the thing\nrepo: {repo}\n---\n\n"
        "Touch `agent_tools/schema.py` and `tests/test_release.py`, not `agent_tools/missing.py`.\n"
    )
    rc = main(["route", "file", "--profile", str(profile), "--from-intake", str(intake_path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "surfaces: agent_tools/schema.py, tests/test_release.py" in out
    slug = route.slugify("Fix the thing")
    task_text = (ws / "work" / slug / "build" / f"{slug}-task.md").read_text()
    assert "surfaces: [agent_tools/schema.py, tests/test_release.py]" in task_text
    assert "budget_usd: 2.0" in task_text
    assert "attempts: []" in task_text
    assert "lint: []" in task_text


def test_file_from_intake_reports_no_surfaces_when_no_backticked_token_resolves(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    (ws / "intake").mkdir()
    intake_path = ws / "intake" / "2026-09-01-fix-thing.md"
    intake_path.write_text(
        f"---\nid: fix-thing\ntitle: Fix the thing\nrepo: {_widget(tmp_path)}\n---\n\n"
        "See `agent_tools/missing.py` for context.\n"
    )
    rc = main(["route", "file", "--profile", str(profile), "--from-intake", str(intake_path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "surfaces: none resolved from the intake body" in out
    slug = route.slugify("Fix the thing")
    task_text = (ws / "work" / slug / "build" / f"{slug}-task.md").read_text()
    assert "surfaces: []" in task_text


def test_file_from_intake_uses_the_slug_field_over_the_title(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    (ws / "intake").mkdir()
    intake_path = ws / "intake" / "2026-09-01-fix-thing.md"
    intake_path.write_text(
        f"---\nid: fix-thing\ntitle: Fix the thing\nrepo: {_widget(tmp_path)}\nslug: named-slug\n---\n\nDo it.\n"
    )
    rc = main(["route", "file", "--profile", str(profile), "--from-intake", str(intake_path)])
    capsys.readouterr()
    assert rc == 0
    assert (ws / "work" / "named-slug" / "build" / "named-slug-task.md").exists()


def test_file_from_intake_refuses_a_path_outside_the_workspace_intake_dir(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("---\nid: x\ntitle: X\nrepo: /repos/widget\n---\n\nBody.\n")
    rc = main(["route", "file", "--profile", str(profile), "--from-intake", str(outside)])
    out = capsys.readouterr().out
    assert rc == 2
    assert outside.exists()
    assert "must name a file directly under" in out


def test_status_reports_landed_once_the_linked_initiatives_one_task_is_done(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    (ws / "intake").mkdir()
    intake_path = ws / "intake" / "2026-09-01-fix-thing.md"
    intake_path.write_text(f"---\nid: fix-thing\ntitle: Fix the thing\nrepo: {_widget(tmp_path)}\n---\n\nDo it.\n")
    rc = main(["route", "file", "--profile", str(profile), "--from-intake", str(intake_path)])
    capsys.readouterr()
    assert rc == 0
    slug = route.slugify("Fix the thing")
    assert isinstance(store_cli.set_state(ws / "runs", slug, f"{slug}-task", "done", "t"), store_cli.StateSet)  # the store is the board
    rc = main(["route", "status", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "intake landed: 1" in out


def _write_harness(tmp_path):
    harness_dir = tmp_path / "harness"
    (harness_dir / ".venv" / "bin").mkdir(parents=True)
    (harness_dir / ".venv" / "bin" / "python").symlink_to(sys.executable)
    (harness_dir / "shell.py").write_text(
        "import sys, json\n"
        "from pathlib import Path\n"
        "Path(__file__).with_name('recorded_argv.json').write_text(json.dumps(sys.argv))\n"
    )
    return harness_dir


def _wait_for(path, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return path.exists()


def _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=None):
    profile = tmp_path / "profile.yaml"
    (tmp_path / "cartridges" / "acme").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cartridges" / "acme" / "cartridge.yaml").write_text("team: acme\n")
    profile.write_text(
        "team: acme\n"
        f"harness_dir: {harness_dir}\n"
        f"workspace_dir: {ws}\n"
        f"cartridges_dir: {tmp_path / 'cartridges'}\n"
        f"provider_profile: {provider_profile or '/opt/providers/acme.yaml'}\n"
    )
    return profile


def _write_provider_profile(tmp_path, tier="deep", effort="high"):
    """A provider profile in its real shape: `tiers` maps each tier the profile
    offers (up to `tier`) to a model, `effort` maps each to `effort`."""
    models = {"cheap": "haiku", "standard": "sonnet", "deep": "opus"}
    offered = ["cheap", "standard", "deep"][: ["cheap", "standard", "deep"].index(tier) + 1]
    tiers = "".join(f"  {name}: {models[name]}\n" for name in offered)
    efforts = "".join(f"  {name}: {effort}\n" for name in offered)
    provider = tmp_path / "provider.yaml"
    provider.write_text(f"command: claude\ntiers:\n{tiers}effort:\n{efforts}")
    return provider


def _init_repo(repo):
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "a"], cwd=repo, check=True)
    (repo / "README.md").write_text("hi\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


@pytest.mark.usefixtures("board_store")
def test_launch_epic_starts_the_harness_detached_with_the_recorded_argv(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "epic",
        "--profile", str(profile),
        "--initiative", str(initiative_dir),
        "--repo", str(repo),
        "--fix-attempts", "3",
    ])
    assert rc == 0
    pid_path = ws / "runs" / "demo-1.pid"
    log_path = ws / "runs" / "demo-1.log"
    assert _wait_for(pid_path)
    assert pid_path.read_text().strip().isdigit()
    assert log_path.exists()
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    expected = route.harness_argv(
        route.parse_profile(profile.read_text()), "epic", "demo-1",
        initiative=str(initiative_dir), repo=str(repo), fix_attempts=3,
    )
    assert argv == expected[1:]
    assert "--fix-attempts" in argv and "3" in argv


@pytest.mark.usefixtures("board_store")
def test_launch_epic_passes_the_repos_base_setting_to_the_harness_as_an_origin_ref(tmp_path):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / ".agent").mkdir()
    (repo / ".agent" / "cartridge.yaml").write_text("base: develop\n")
    for args in (
        ["add", "-A"], ["commit", "-q", "-m", "base setting"], ["branch", "develop"],
        ["init", "-q", "--bare", str(tmp_path / "origin.git")],
        ["remote", "add", "origin", str(tmp_path / "origin.git")], ["push", "-q", "origin", "develop"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo),
    ])

    assert rc == 0
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[argv.index("--base") + 1] == "origin/develop"


def test_launch_rescue_passes_an_explicit_base_to_the_harness(tmp_path):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    for args in (
        ["branch", "release"], ["init", "-q", "--bare", str(tmp_path / "origin.git")],
        ["remote", "add", "origin", str(tmp_path / "origin.git")], ["push", "-q", "origin", "release"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "rescue", "--profile", str(profile), "--initiative", str(initiative_dir),
        "--task", "t1", "--repo", str(repo), "--base", "release",
    ])

    assert rc == 0
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[argv.index("--base") + 1] == "origin/release"


@pytest.mark.usefixtures("board_store")
def test_launch_epic_passes_a_chosen_base_for_a_repo_with_no_origin_and_nothing_otherwise(tmp_path):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    recorded = harness_dir / "recorded_argv.json"

    assert main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)]) == 0
    assert _wait_for(recorded)
    assert "--base" not in json.loads(recorded.read_text())

    recorded.unlink()
    assert main([
        "route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo),
        "--base", "trunk",
    ]) == 0
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[argv.index("--base") + 1] == "trunk"


def test_a_remote_launch_refuses_an_explicit_base_the_host_command_would_drop():
    import argparse

    assert cli._dropped_options(argparse.Namespace(base="develop")) == ["--base"]
    assert cli._dropped_options(argparse.Namespace(base=None)) == []


@pytest.mark.usefixtures("board_store")
def test_launch_epic_merges_same_phase_ready_tickets_before_dispatch(tmp_path, capsys):
    # same-phase-tickets-that-share-a-file-are-merged-wire-merge-into-lint-and-launch:
    # the merge (and its file writes) must land before the detached harness
    # is started, so the harness — and anything reading the initiative dir
    # after this call — finds the merged ticket, not the original two.
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    build = initiative_dir / "p1"
    build.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    t1 = build / "t1.md"
    t2 = build / "t2.md"
    t1.write_text(
        "---\nid: t1\ntitle: First\nphase: p1\nstate: ready\nsurfaces: [agent_tools/x.py]\n---\nfirst ticket\n",
    )
    t2.write_text(
        "---\nid: t2\ntitle: Second\nphase: p1\nstate: ready\nsurfaces: [agent_tools/x.py]\n---\nsecond ticket\n",
    )
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "epic",
        "--profile", str(profile),
        "--initiative", str(initiative_dir),
        "--repo", str(repo),
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "merged: t1 + t2 -> t1 (shared agent_tools/x.py)" in out.splitlines()
    pid_path = ws / "runs" / "demo-1.pid"
    assert _wait_for(pid_path)
    merged_fields, _ = route.parse_frontmatter(t1.read_text(encoding="utf-8"))
    assert merged_fields["state"] == "ready"
    assert merged_fields["title"] == "First; Second"
    dropped_fields, _ = route.parse_frontmatter(t2.read_text(encoding="utf-8"))
    assert dropped_fields["state"] == "dropped"
    assert dropped_fields["merged_into"] == "t1"


@pytest.mark.usefixtures("board_store")
def test_launch_threads_the_profiles_spend_window_ceiling_into_the_usage_gate(tmp_path, monkeypatch, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    profile.write_text(profile.read_text() + "spend:\n  window_ceiling_usd: 42\n")
    captured = {}

    def fake_gather(runs_dir, now, ceiling_usd=None, usage=None):
        captured["ceiling_usd"] = ceiling_usd
        return _unmeasured_window(runs_dir, now)

    monkeypatch.setattr(usage_window, "gather", fake_gather)

    rc = main([
        "route", "launch", "epic",
        "--profile", str(profile),
        "--initiative", str(initiative_dir),
        "--repo", str(repo),
    ])
    assert rc == 0
    assert captured["ceiling_usd"] == 42.0


@pytest.mark.usefixtures("board_store")
def test_launch_refuses_on_a_weekly_breach_even_though_the_window_is_not_close(tmp_path, monkeypatch, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    profile.write_text(profile.read_text() + "spend:\n  window_ceiling_usd: 100\n  weekly_ceiling_usd: 100\n")

    def fake_gather(runs_dir, now, ceiling_usd=None, usage=None):
        return Window(start=_USAGE_START, end=_USAGE_END, spent_usd=10.0, ceiling_usd=ceiling_usd,
                      burn_usd_per_hour=0.0, runs_in_flight=0)

    def fake_gather_weekly(runs_dir, now, weekly_ceiling_usd=None, usage=None, store_spend=None, reset=None):
        return Window(start=_USAGE_START, end=_USAGE_END, spent_usd=95.0, ceiling_usd=weekly_ceiling_usd,
                      burn_usd_per_hour=0.0, runs_in_flight=0)

    monkeypatch.setattr(usage_window, "gather", fake_gather)
    monkeypatch.setattr(usage_window, "gather_weekly", fake_gather_weekly)

    rc = main([
        "route", "launch", "epic",
        "--profile", str(profile),
        "--initiative", str(initiative_dir),
        "--repo", str(repo),
    ])
    out = capsys.readouterr().out
    assert rc == 2
    assert "weekly" in out


@pytest.mark.usefixtures("board_store")
def test_launch_epic_passes_node_cap_usd_from_the_profile_into_the_recorded_argv(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    profile.write_text(profile.read_text() + "spend:\n  node_cap_usd: 2.00\n")

    rc = main([
        "route", "launch", "epic",
        "--profile", str(profile),
        "--initiative", str(initiative_dir),
        "--repo", str(repo),
    ])
    assert rc == 0
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[-2:] == ["--node-cap-usd", "2.0"]


def test_launch_decompose_starts_the_harness_detached_with_the_recorded_argv(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "2026-09-04-fix-thing.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    assert rc == 0
    pid_path = ws / "runs" / "fix-thing-1.pid"
    assert _wait_for(pid_path)
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    expected = route.harness_argv(
        route.parse_profile(profile.read_text()), "decompose", "fix-thing-1",
        idea=str(idea), initiative_id="fix-thing", repo="git@example.com:acme/widget.git",
    )
    assert argv == expected[1:]


def test_launch_decompose_hands_the_harness_the_intake_repo(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    repo = tmp_path / "widget"
    idea = ws / "intake" / "2026-10-19-read-the-repo.md"
    idea.write_text(f"---\nid: read-the-repo\ntitle: Read the repo\nrepo: {repo}\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "read-the-repo",
    ])
    assert rc == 0
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[argv.index("--repo") + 1] == str(repo)


def test_launch_decompose_writes_initiative_md_from_the_idea_before_launching(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "2026-09-04-fix-thing.md"
    idea.write_text(
        "---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nDo the thing.\n"
    )
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    assert rc == 0
    initiative_md = ws / "work" / "fix-thing" / "initiative.md"
    fields, body = route.parse_frontmatter(initiative_md.read_text())
    assert fields == {
        "id": "fix-thing",
        "title": "Fix thing",
        "repo": "git@example.com:acme/widget.git",
        "intake": "intake/2026-09-04-fix-thing.md",
    }
    assert body == "Do the thing."


def test_launch_decompose_leaves_an_existing_initiative_md_untouched(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nBody\n")
    initiative_md = ws / "work" / "fix-thing" / "initiative.md"
    initiative_md.parent.mkdir(parents=True)
    initiative_md.write_text("---\nid: fix-thing\ntitle: Fix thing\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert initiative_md.read_text() == "---\nid: fix-thing\ntitle: Fix thing\n---\n\nBody\n"
    assert sum(1 for line in out.splitlines() if "already exists" in line) == 1


def test_launch_decompose_refreshes_initiative_md_when_the_intake_changes(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nDo the new thing.\n")
    initiative_md = ws / "work" / "fix-thing" / "initiative.md"
    initiative_md.parent.mkdir(parents=True)
    initiative_md.write_text(
        "---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\nintake: intake/idea.md\n---\n\nOld body.\n"
    )
    old = time.time() - 10
    os.utime(initiative_md, (old, old))
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    fields, body = route.parse_frontmatter(initiative_md.read_text())
    assert fields == {
        "id": "fix-thing",
        "title": "Fix thing",
        "repo": "git@example.com:acme/widget.git",
        "intake": "intake/idea.md",
    }
    assert body == "Do the new thing."
    assert f"routing: initiative.md refreshed from {idea}" in out


def test_launch_decompose_keeps_initiative_md_when_tickets_exist(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nDo the new thing.\n")
    initiative_md = ws / "work" / "fix-thing" / "initiative.md"
    initiative_md.parent.mkdir(parents=True)
    initiative_md.write_text("---\nid: fix-thing\ntitle: Fix thing\n---\n\nOld body.\n")
    ticket = ws / "work" / "fix-thing" / "build" / "fix-thing.md"
    ticket.parent.mkdir(parents=True)
    ticket.write_text("---\nid: fix-thing\n---\n\nDo it.\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert initiative_md.read_text() == "---\nid: fix-thing\ntitle: Fix thing\n---\n\nOld body.\n"
    assert "routing: initiative.md kept: tickets exist" in out


def test_launch_writes_launched_json_naming_the_lock_holder(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    fresh = datetime.datetime.now(datetime.UTC).isoformat()
    leader.write(ws / "runs", {"session": "alice", "pid": 1, "host": "some-other-host", "taken_at": fresh, "heartbeat_at": fresh})

    rc = main([
        "route", "launch", "decompose", "--label", "alice",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    assert rc == 0
    launched_path = ws / "runs" / "fix-thing-1.launched.json"
    assert _wait_for(launched_path)
    assert json.loads(launched_path.read_text())["launched_by"] == "alice"


def test_launch_does_not_reuse_a_run_id_present_only_in_the_store(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    conn = sqlite3.connect(ws / "runs" / "cox.db")
    conn.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO runs (run_id) VALUES ('fix-thing-1')")
    conn.commit()
    conn.close()

    rc = main([
        "route", "launch", "decompose", "--no-claim",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    assert rc == 0
    assert _wait_for(ws / "runs" / "fix-thing-2.launched.json")
    assert not (ws / "runs" / "fix-thing-1.launched.json").exists()


def test_launch_with_no_claim_writes_launched_json_with_no_launched_by_key(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
        "--no-claim",
    ])
    assert rc == 0
    launched_path = ws / "runs" / "fix-thing-1.launched.json"
    assert _wait_for(launched_path)
    assert "launched_by" not in json.loads(launched_path.read_text())


def test_launch_dry_run_prints_argv_and_starts_nothing(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose", "--dry-run",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert "fix-thing-1" in out
    assert f"trace {ws / 'runs' / 'fix-thing-1-trace'}" in out
    assert not (ws / "runs" / "fix-thing-1.pid").exists()
    assert not (ws / "runs" / "fix-thing-1.log").exists()
    assert not (harness_dir / "recorded_argv.json").exists()


def test_launch_decompose_dry_run_prints_the_initiative_path_and_writes_nothing(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "decompose", "--dry-run",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    out = capsys.readouterr().out
    initiative_md = ws / "work" / "fix-thing" / "initiative.md"
    assert rc == 0
    assert str(initiative_md) in out
    assert not initiative_md.exists()
    assert not (harness_dir / "recorded_argv.json").exists()


def test_launch_rescue_dry_run_prints_argv_pid_log_and_trace(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    repo = tmp_path / "repo"
    _init_repo(repo)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main([
        "route", "launch", "rescue", "--dry-run",
        "--profile", str(profile),
        "--initiative", str(initiative_dir),
        "--task", "T1",
        "--repo", str(repo),
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert "rescue --team acme" in out
    assert f"--initiative {initiative_dir} --repo {repo} --task T1" in out
    assert f"pid {ws / 'runs' / 'demo-1.pid'}" in out
    assert f"log {ws / 'runs' / 'demo-1.log'}" in out
    assert f"trace {ws / 'runs' / 'demo-1-trace'}" in out
    assert not (ws / "runs" / "demo-1.pid").exists()


def test_launch_rescue_without_task_exits_2():
    with pytest.raises(SystemExit) as exc:
        main(["route", "launch", "rescue", "--initiative", "work/demo"])
    assert exc.value.code == 2


def test_launch_cos_dry_run_prints_argv_pid_log_and_trace(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main(["route", "launch", "cos", "--dry-run", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "dry-run:" in out and "cos" in out
    assert "pid " in out
    assert "log " in out
    assert "trace " in out
    assert not (ws / "runs" / "cos-1.pid").exists()


def _dry_run_output(tmp_path, capsys, chair_text):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    if chair_text is not None:
        (ws / "runs" / "chair.json").write_text(chair_text)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "cos", "--dry-run", "--profile", str(profile)])
    assert rc == 0
    return capsys.readouterr().out


def _dry_run_model_line(tmp_path, capsys, record):
    out = _dry_run_output(tmp_path, capsys, None if record is None else json.dumps(record))
    return [line for line in out.splitlines() if line.startswith("model ")]


_STALE_RECORD = {
    "session": "old", "pid": 1, "host": "elsewhere", "runs": [],
    "taken_at": "2020-01-01T00:00:00+00:00", "heartbeat_at": "2020-01-01T00:00:00+00:00",
}


def test_launch_dry_run_shows_the_model_a_chair_record_holds(tmp_path, capsys):
    assert _dry_run_model_line(tmp_path, capsys, {**_STALE_RECORD, "model": "opus"}) == ["model opus"]


def test_launch_dry_run_shows_none_for_a_record_without_a_model(tmp_path, capsys):
    assert _dry_run_model_line(tmp_path, capsys, _STALE_RECORD) == ["model none"]


def test_launch_dry_run_shows_none_with_no_record(tmp_path, capsys):
    assert _dry_run_model_line(tmp_path, capsys, None) == ["model none"]


def test_launch_dry_run_reports_an_unreadable_record_once_and_shows_none(tmp_path, capsys):
    out = _dry_run_output(tmp_path, capsys, "{not json")
    assert out.count("lock file unreadable") == 1
    assert "model none" in out.splitlines()


def test_launch_sweep_dry_run_prints_the_built_argv_with_a_label(capsys):
    rc = main([
        "route", "launch", "sweep", "--dry-run",
        "--idea", "plans/idea.md",
        "--initiative-id", "fix-thing",
        "--label", "alice",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == "dry-run: sweep --idea plans/idea.md --initiative-id fix-thing --label alice\n"


def test_launch_sweep_dry_run_omits_label_when_not_passed(capsys):
    rc = main([
        "route", "launch", "sweep", "--dry-run",
        "--idea", "plans/idea.md",
        "--initiative-id", "fix-thing",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == "dry-run: sweep --idea plans/idea.md --initiative-id fix-thing\n"


def test_launch_refuses_a_missing_profile(tmp_path, capsys):
    missing = tmp_path / "no-such-profile.yaml"
    rc = main(["route", "launch", "epic", "--profile", str(missing), "--initiative", str(tmp_path / "x")])
    out = capsys.readouterr().out
    assert rc == 2
    assert "no profile" in out


def test_launch_cos_refuses_a_missing_profile(tmp_path, capsys):
    missing = tmp_path / "no-such-profile.yaml"
    rc = main(["route", "launch", "cos", "--profile", str(missing)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "no profile" in out


def test_launch_cos_refuses_when_a_cos_run_is_already_live(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "runs" / "cos-1.pid").write_text(str(os.getpid()))  # alive: the test process itself
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "cos", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "already running" in out


def test_launch_cos_refuses_while_a_held_lease_names_another_run_of_the_prefix(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "runs" / "cos-4.pid").write_text(str(os.getpid()))  # alive and holding the lease; a dead pid is exited whatever the lease says
    leases_table(ws / "runs", ("runs:cos", "cos-4", "2999-01-01T00:00:00Z"))
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "cos", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "cos-4 is already running" in out


def test_launch_refuses_a_bad_graph_name(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    with pytest.raises(SystemExit) as exc:
        main(["route", "launch", "bogus", "--profile", str(profile)])
    assert exc.value.code == 2
    assert list((ws / "runs").iterdir()) == []


def test_launch_refuses_when_the_harness_venv_is_missing(tmp_path, capsys):
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    harness_dir = tmp_path / "harness"  # no .venv/bin/python, no shell.py
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(tmp_path / "x")])
    out = capsys.readouterr().out
    assert rc == 2
    assert "harness venv missing" in out


@pytest.mark.usefixtures("board_store")
def test_launch_epic_refuses_when_initiative_md_is_missing(tmp_path, capsys, monkeypatch):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    # The store is the board, so the initiative has its row; only its file is missing. The chair lease names another
    # machine, so this one is a lane host: it reads the rows and never exports the files.
    monkeypatch.setattr(cli.chair_read_lease, "read_lease", lambda *_a, **_k: {**cli.chair_read_lease.ABSENT, "host": "chair-host"})
    assert run_store.upsert_row(ws / "runs", {"kind": "initiative", "initiative": "demo", "task_id": "demo", "phase": "",
                                              "state": "todo", "needs": [], "surfaces": [], "title": "Demo", "body": "",
                                              "extra": {"repo": str(tmp_path / "repo")}})
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "no initiative.md" in out


@pytest.mark.usefixtures("board_store")
def test_launch_epic_refuses_when_the_repo_is_unresolvable(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "no --repo" in out


@pytest.mark.usefixtures("board_store")
def test_launch_epic_refuses_when_the_repo_is_dirty(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "dirty.txt").write_text("uncommitted\n")
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "uncommitted changes" in out


@pytest.mark.usefixtures("board_store")
def test_launch_epic_refuses_when_the_initiative_already_has_a_live_run(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    (ws / "runs" / "demo-1.pid").write_text(str(os.getpid()))  # alive: the test process itself
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "already running" in out


def test_launch_decompose_refuses_when_the_idea_file_is_missing(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "decompose", "--profile", str(profile), "--idea", str(tmp_path / "no.md"), "--initiative-id", "x"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "no idea file" in out


_PROSE_IDEAS = [
    "some text",
    "Fix the loader. It breaks",
    "add v1.2 support",
    "fix the a/b thing",
    "refactor e.g. the loader",
    "two\nlines",
    "ship it\n",
]


@pytest.mark.parametrize("idea", _PROSE_IDEAS)
def test_launch_decompose_refuses_prose_given_as_the_idea_path(tmp_path, capsys, idea):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "decompose", "--profile", str(profile), "--idea", idea, "--initiative-id", "x"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "routing: --idea takes a file path; got text (write it to a file or use route file --intake)" in out
    assert "no idea file" not in out


@pytest.mark.parametrize(
    ("value", "exists", "expected"),
    [
        *[(idea, False, True) for idea in _PROSE_IDEAS],
        ("my idea", True, False),
        ("/tmp/my notes.md", False, False),
        ("~/ideas/my notes.txt", False, False),
        ("./notes", False, False),
        ("idea.md", False, False),
        ("ideas", False, False),
    ],
)
def test_idea_is_text_only_for_prose_that_is_not_a_file(value, exists, expected):
    assert _idea_is_text(value, exists) is expected


def test_launch_decompose_still_names_a_missing_path_that_has_no_prose_in_it(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "decompose", "--profile", str(profile), "--idea", "ideas.md", "--initiative-id", "x"])
    assert rc == 2
    assert "no idea file at ideas.md" in capsys.readouterr().out


def _decompose_idea(tmp_path):
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir()
    idea = ws / "intake" / "fix-thing.md"
    idea.write_text("---\nid: fix-thing\ntitle: Fix thing\nrepo: git@example.com:acme/widget.git\n---\n\nBody\n")
    return ws, idea


def test_launch_decompose_task_ids_ordinal_reaches_the_backend_argv(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws, idea = _decompose_idea(tmp_path)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main([
        "route", "launch", "decompose", "--profile", str(profile), "--idea", str(idea),
        "--initiative-id", "fix-thing", "--task-ids", "ordinal",
    ])
    assert rc == 0
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[argv.index("--task-ids") + 1] == "ordinal"


def test_the_chair_sequence_argv_is_accepted_by_route_launch_decompose(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws, idea = _decompose_idea(tmp_path)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    chair_argv = argv_for({"kind": "launch_decompose", "intake_ids": [str(idea)]}, "fix-thing", "sequence")
    assert chair_argv is not None
    rc = main([*chair_argv[1:], "--profile", str(profile), "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "--task-ids ordinal" in out


def test_a_launch_whose_backend_exits_at_once_is_reported_failed_not_started(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    (harness_dir / "shell.py").write_text(
        "import sys\nprint('shell.py: error: unrecognized arguments: --task-ids ordinal', file=sys.stderr)\nsys.exit(2)\n"
    )
    ws, idea = _decompose_idea(tmp_path)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "decompose", "--profile", str(profile), "--idea", str(idea), "--initiative-id", "fix-thing"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "routing: launch failed: shell.py: error: unrecognized arguments: --task-ids ordinal" in out
    assert "run fix-thing-1" not in out
    assert "initiative.md" in out and "left in place" in out
    assert not (ws / "runs" / "fix-thing-1.pid").exists()
    assert not (ws / "runs" / "fix-thing-1.launched.json").exists()


@pytest.mark.usefixtures("board_store")
def test_launch_epic_whose_backend_exits_at_once_is_reported_failed_not_started(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    (harness_dir / "shell.py").write_text("import sys\nprint('boom', file=sys.stderr)\nsys.exit(2)\n")
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "routing: launch failed: boom" in out
    assert "run demo-1" not in out


def test_wait_for_exit_returns_the_code_of_a_finished_child_and_none_for_a_running_one():
    done = types.SimpleNamespace(poll=lambda: 3)
    running = types.SimpleNamespace(poll=lambda: None)
    ticks = iter(range(100))
    never = lambda: False  # noqa: E731
    assert _wait_for_exit(done, never, 2.0, sleep=lambda s: None, clock=lambda: next(ticks)) == 3
    assert _wait_for_exit(running, never, 2.0, sleep=lambda s: None, clock=lambda: next(ticks)) is None


def test_wait_for_exit_stops_waiting_as_soon_as_the_log_shows_the_graph_started():
    polls = []
    running = types.SimpleNamespace(poll=lambda: polls.append(1))
    ticks = iter(range(1000))
    assert _wait_for_exit(running, lambda: len(polls) >= 3, 600.0, sleep=lambda s: None, clock=lambda: next(ticks)) is None
    assert len(polls) == 3


def test_a_backend_that_logs_the_started_marker_ends_the_wait_before_the_timeout(tmp_path, monkeypatch, capsys):
    harness_dir = _write_harness(tmp_path)
    (harness_dir / "shell.py").write_text(
        f"import time\nprint({_LAUNCH_STARTED_MARKER!r} + 'x', flush=True)\ntime.sleep(4)\n"
    )
    ws, idea = _decompose_idea(tmp_path)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    monkeypatch.setattr(cli, "_LAUNCH_SETTLE_S", 30)
    began = time.monotonic()
    rc = main(["route", "launch", "decompose", "--profile", str(profile), "--idea", str(idea), "--initiative-id", "fix-thing"])
    assert rc == 0
    assert time.monotonic() - began < 3.5
    assert "run fix-thing-1" in capsys.readouterr().out


def test_the_harness_prints_the_marker_the_launcher_waits_for():
    harness_cli = Path(__file__).resolve().parents[2] / "graphs" / "harness" / "cli_launch.py"
    assert f'print(f"{_LAUNCH_STARTED_MARKER}{{run_id}}", flush=True)' in harness_cli.read_text(encoding="utf-8")


def test_the_chair_sequence_argv_is_parsed_by_the_real_harness_parser(tmp_path, capsys):
    """The fake backend parses its argv with the harness's own parser, so a flag the front end takes and the backend refuses fails here."""
    graphs_dir = Path(__file__).resolve().parents[2] / "graphs"
    harness_dir = _write_harness(tmp_path)
    (harness_dir / "shell.py").write_text(
        "import sys, json\n"
        "from pathlib import Path\n"
        # The symlinked interpreter loses its venv's site-packages, so the child borrows this process's path.
        f"sys.path[:0] = {[str(graphs_dir), str(graphs_dir.parent / 'cartridges'), *sys.path]!r}\n"
        "import harness.cli as cli\n"
        "parsed = cli._build_parser(cli.discover()).parse_args(sys.argv[1:])\n"
        "Path(__file__).with_name('parsed.json').write_text(json.dumps({'task_ids': parsed.task_ids}))\n"
    )
    ws, idea = _decompose_idea(tmp_path)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    chair_argv = argv_for({"kind": "launch_decompose", "intake_ids": [str(idea)]}, "fix-thing", "sequence")
    assert chair_argv is not None
    rc = main([*chair_argv[1:], "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0, out
    parsed = harness_dir / "parsed.json"
    assert _wait_for(parsed, timeout=20)
    assert json.loads(parsed.read_text()) == {"task_ids": "ordinal"}


@pytest.mark.usefixtures("board_store")
def test_a_dead_epic_launch_removes_its_ceiling_files_and_names_the_loop_claim_it_took(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    (harness_dir / "shell.py").write_text("import sys\nprint('boom', file=sys.stderr)\nsys.exit(2)\n")
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    provider = _write_provider_profile(tmp_path, tier="deep", effort="high")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)
    rc = main([
        "route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir),
        "--repo", str(repo), "--tier-ceiling", "standard",
    ])
    out = capsys.readouterr().out
    assert rc == 1
    assert "routing: launch failed: boom" in out
    assert "loop claim this launch took is still held" in out
    assert not list((ws / "runs").glob("*.provider-profile.yaml"))
    assert not list((ws / "runs").glob("*.ceiling.json"))


def test_a_dead_launch_with_no_claim_does_not_mention_a_loop_claim(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    (harness_dir / "shell.py").write_text("import sys\nprint('boom', file=sys.stderr)\nsys.exit(2)\n")
    ws, idea = _decompose_idea(tmp_path)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    rc = main([
        "route", "launch", "decompose", "--profile", str(profile), "--idea", str(idea),
        "--initiative-id", "fix-thing", "--no-claim",
    ])
    out = capsys.readouterr().out
    assert rc == 1
    assert "loop claim" not in out


def test_launch_refuses_a_profile_missing_a_key_harness_argv_needs(tmp_path, capsys):
    ws = tmp_path / "workspace"
    ws.mkdir()
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: acme\nworkspace_dir: {ws}\n")  # no harness_dir, cartridges_dir, provider_profile
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(tmp_path / "x")])
    out = capsys.readouterr().out
    assert rc == 2
    assert "harness_dir not set" in out


def test_launch_refuses_a_tier_ceiling_above_the_profiles_own_ceiling(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    provider = _write_provider_profile(tmp_path, tier="standard", effort="high")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
        "--tier-ceiling", "deep",
    ])
    out = capsys.readouterr().out
    assert rc == 2
    assert "standard" in out and "deep" in out
    assert not (ws / "runs" / "fix-thing-1.pid").exists()
    assert not list((ws / "runs").glob("*.ceiling.json"))


@pytest.mark.usefixtures("board_store")
def test_launch_epic_with_a_tightening_ceiling_writes_the_overlaid_profile_and_ceiling_record(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    provider = _write_provider_profile(tmp_path, tier="deep", effort="high")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)

    rc = main([
        "route", "launch", "epic",
        "--profile", str(profile),
        "--initiative", str(initiative_dir),
        "--repo", str(repo),
        "--tier-ceiling", "standard",
        "--effort-ceiling", "low",
    ])
    assert rc == 0
    run_id = "demo-1"
    assert _wait_for(ws / "runs" / f"{run_id}.pid")
    ceiling_path = ws / "runs" / f"{run_id}.ceiling.json"
    assert ceiling_path.exists()
    record = json.loads(ceiling_path.read_text())
    assert record["requested"] == {"tier": "standard", "effort": "low"}
    assert record["applied"] == {"tier": "standard", "effort": "low"}
    overlaid_path = Path(record["profile"])
    overlaid = yaml.safe_load(overlaid_path.read_text())
    assert overlaid["tiers"] == {"cheap": "haiku", "standard": "sonnet", "deep": "sonnet"}
    assert overlaid["effort"] == {"cheap": "low", "standard": "low", "deep": "low"}
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[argv.index("--provider-profile") + 1] == str(overlaid_path)


def _epic_launch_with_ceilings(tmp_path, provider, *flags):
    """Run the real `cox route launch epic` against `provider`; returns `(rc, ws, harness_dir)`."""
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)
    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo), *flags])
    return rc, ws, harness_dir


@pytest.mark.usefixtures("board_store")
def test_fit_ceilings_launches_at_the_profiles_top_when_the_verdict_ceiling_is_above_it(tmp_path):
    provider = _write_provider_profile(tmp_path, tier="standard", effort="high")
    rc, ws, harness_dir = _epic_launch_with_ceilings(tmp_path, provider, "--tier-ceiling", "deep", "--fit-ceilings")
    assert rc == 0
    assert _wait_for(ws / "runs" / "demo-1.pid")
    record = json.loads((ws / "runs" / "demo-1.ceiling.json").read_text())
    assert record["requested"] == {"tier": "deep", "effort": None}
    assert record["applied"] == {"tier": "standard", "effort": None}
    assert _wait_for(harness_dir / "recorded_argv.json")


@pytest.mark.usefixtures("board_store")
def test_fit_ceilings_names_each_ceiling_it_drops_for_a_profile_that_declares_no_tiers(tmp_path, capsys):
    provider = tmp_path / "provider.yaml"
    provider.write_text("command: claude\n")
    rc, ws, _ = _epic_launch_with_ceilings(tmp_path, provider, "--tier-ceiling", "standard", "--effort-ceiling", "high", "--fit-ceilings")
    out = capsys.readouterr().out
    assert rc == 0
    assert "routing: ceiling fitted: tier standard -> none" in out
    assert "routing: ceiling fitted: effort high -> none" in out
    assert _wait_for(ws / "runs" / "demo-1.pid")


def test_fitted_notes_name_a_lowered_or_dropped_ceiling_and_are_empty_when_nothing_changed():
    from agent_tools.cli_route_launch import fitted_notes

    assert fitted_notes(("standard", "high"), ("standard", "high")) == []
    assert fitted_notes((None, None), (None, None)) == []
    assert fitted_notes(("standard", None), ("cheap", None)) == ["routing: ceiling fitted: tier standard -> cheap"]
    assert len(fitted_notes(("standard", "high"), (None, None))) == 2


@pytest.mark.usefixtures("board_store")
def test_fit_ceilings_names_a_ceiling_it_lowers_for_a_profile_that_tops_out_below_it(tmp_path, capsys):
    provider = _write_provider_profile(tmp_path, tier="cheap", effort="low")
    rc, ws, _ = _epic_launch_with_ceilings(tmp_path, provider, "--tier-ceiling", "standard", "--fit-ceilings")
    assert rc == 0
    assert "routing: ceiling fitted: tier standard -> cheap" in capsys.readouterr().out
    assert _wait_for(ws / "runs" / "demo-1.pid")


@pytest.mark.usefixtures("board_store")
def test_a_ceiling_without_fit_ceilings_still_refuses_a_profile_that_declares_no_tiers(tmp_path, capsys):
    provider = tmp_path / "provider.yaml"
    provider.write_text("command: claude\n")
    rc, ws, _ = _epic_launch_with_ceilings(tmp_path, provider, "--tier-ceiling", "standard")
    assert rc == 2
    assert "unset" in capsys.readouterr().out
    assert not list((ws / "runs").glob("*.ceiling.json"))


def test_launch_with_no_ceiling_flags_writes_no_ceiling_record(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    provider = _write_provider_profile(tmp_path, tier="deep", effort="high")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
    ])
    assert rc == 0
    assert _wait_for(ws / "runs" / "fix-thing-1.pid")
    assert not list((ws / "runs").glob("*.ceiling.json"))
    recorded = harness_dir / "recorded_argv.json"
    assert _wait_for(recorded)
    argv = json.loads(recorded.read_text())
    assert argv[argv.index("--provider-profile") + 1] == str(provider)


def test_launch_with_only_a_tier_ceiling_leaves_effort_unset_in_the_ceiling_record(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    provider = _write_provider_profile(tmp_path, tier="deep", effort="high")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
        "--tier-ceiling", "standard",
    ])
    assert rc == 0
    ceiling_path = ws / "runs" / "fix-thing-1.ceiling.json"
    record = json.loads(ceiling_path.read_text())
    assert record["requested"] == {"tier": "standard", "effort": None}
    assert record["applied"] == {"tier": "standard", "effort": None}


def test_launch_dry_run_with_a_ceiling_writes_no_provider_profile_or_ceiling_file(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    provider = _write_provider_profile(tmp_path, tier="deep", effort="high")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)

    rc = main([
        "route", "launch", "decompose", "--dry-run",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
        "--tier-ceiling", "standard",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert "fix-thing-1.provider-profile.yaml" in out
    assert not (ws / "runs" / "fix-thing-1.provider-profile.yaml").exists()
    assert not (ws / "runs" / "fix-thing-1.ceiling.json").exists()
    assert not (ws / "runs" / "fix-thing-1.pid").exists()


def test_launch_refuses_when_the_provider_profile_is_missing_and_a_ceiling_is_requested(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)  # default provider_profile path does not exist

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
        "--tier-ceiling", "standard",
    ])
    out = capsys.readouterr().out
    assert rc == 2
    assert "provider profile" in out
    assert not (ws / "runs" / "fix-thing-1.pid").exists()


def test_launch_refuses_when_the_provider_profile_is_not_valid_yaml(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    provider = tmp_path / "broken.yaml"
    provider.write_text("tier: [unterminated\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
        "--tier-ceiling", "standard",
    ])
    out = capsys.readouterr().out
    assert rc == 2
    assert "not valid YAML" in out
    assert not (ws / "runs" / "fix-thing-1.pid").exists()


def _stopped_window(*_a, **_k) -> Window:
    return Window(start=_USAGE_START, end=_USAGE_END, spent_usd=95.0, ceiling_usd=10.0,
                  burn_usd_per_hour=90.0, runs_in_flight=3)


def test_launch_refuses_before_starting_when_usage_verdict_is_stop(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(usage_window, "gather", _stopped_window)
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main(["route", "launch", "cos", "--dry-run", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 2
    assert "usage stop" in out
    assert "hard stop at 99%" in out
    assert not (ws / "runs" / "cos-1.pid").exists()


def test_launch_with_force_overrides_a_usage_stop_and_continues(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(usage_window, "gather", _stopped_window)
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    profile = _write_launch_profile(tmp_path, harness_dir, ws)

    rc = main(["route", "launch", "cos", "--dry-run", "--force", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "overridden by --force" in out
    assert "dry-run:" in out and "cos" in out


def _held_initiative(tmp_path):
    """An epic whose ready phase-3 task sits behind a blocked phase-2 task."""
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    (initiative_dir / "2-edge").mkdir(parents=True)
    (initiative_dir / "3-hooks").mkdir()
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    (initiative_dir / "2-edge" / "cli.md").write_text("---\nid: cli\nstate: blocked\n---\n\nHELD.\n")
    (initiative_dir / "3-hooks" / "hooks.md").write_text("---\nid: hooks\nstate: ready\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    argv = ["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)]
    return ws, argv


@pytest.mark.usefixtures("board_store")
def test_launch_epic_refuses_a_blocked_item_and_force_alone_does_not_lift_it(tmp_path, capsys):
    ws, argv = _held_initiative(tmp_path)
    rc = main([*argv, "--force"])
    out = capsys.readouterr().out
    assert rc == 2
    assert len(out.strip().splitlines()) == 1
    assert "2-edge/cli.md" in out and "--include-blocked" in out
    assert not (ws / "runs" / "demo-1.pid").exists()


@pytest.mark.usefixtures("board_store")
def test_launch_epic_include_blocked_alone_launches_with_the_override_line(tmp_path, capsys):
    ws, argv = _held_initiative(tmp_path)
    rc = main([*argv, "--include-blocked"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "override: launching demo despite blocked 2-edge/cli.md" in out
    assert _wait_for(ws / "runs" / "demo-1.pid")


@pytest.mark.usefixtures("board_store")
def test_launch_epic_both_flags_lift_the_blocked_guard_and_the_usage_stop(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(usage_window, "gather", _stopped_window)
    ws, argv = _held_initiative(tmp_path)
    rc = main([*argv, "--force", "--include-blocked"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "despite blocked 2-edge/cli.md" in out
    assert "overridden by --force" in out
    assert _wait_for(ws / "runs" / "demo-1.pid")


@pytest.mark.usefixtures("board_store")
def test_launch_epic_include_blocked_alone_does_not_lift_a_usage_stop(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(usage_window, "gather", _stopped_window)
    ws, argv = _held_initiative(tmp_path)
    rc = main([*argv, "--include-blocked"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "usage stop" in out
    assert not (ws / "runs" / "demo-1.pid").exists()


def _waiting_initiative(tmp_path, dep_state, approved_record):
    """An epic whose one ready task `child` needs `parent`, which is in `dep_state` and, when `approved_record`, has an approved run record."""
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    repo = tmp_path / "repo"
    _init_repo(repo)
    initiative_dir = ws / "work" / "demo"
    (initiative_dir / "1-base").mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text(f"---\nid: demo\ntitle: Demo\nrepo: {repo}\nland_at: task\n---\n\nBody\n")
    (initiative_dir / "1-base" / "parent.md").write_text(f"---\nid: parent\nstate: {dep_state}\n---\n\nBody\n")
    (initiative_dir / "1-base" / "child.md").write_text("---\nid: child\nstate: ready\nneeds: [parent]\n---\n\nBody\n")
    tasks = ws / "runs" / "prior" / "tasks" / "1-base"
    tasks.mkdir(parents=True)
    if approved_record:
        record = {"review": {"verdict": "approve"}, "arbitration": {"verdict": "approve"}, "landed": False, "branch": "b1"}
        (tasks / "parent.json").write_text(json.dumps(record))
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    return ws, ["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)], repo


@pytest.mark.usefixtures("board_store")
def test_relaunch_blocked_on_an_approved_task_prints_the_wait_line_and_the_stranded_remedy(tmp_path, capsys):
    ws, argv, repo = _waiting_initiative(tmp_path, "approved", approved_record=True)
    rc = main(argv)
    lines = capsys.readouterr().out.splitlines()
    assert rc == 0
    assert "child waits on parent (approved)" in lines
    assert lines[lines.index("child waits on parent (approved)") + 1] == f"cox runs land prior --task parent --repo {repo}"
    assert _wait_for(ws / "runs" / "demo-1.pid")


@pytest.mark.usefixtures("board_store")
def test_relaunch_blocked_on_a_quarantined_task_prints_the_wait_line_with_that_state(tmp_path, capsys):
    ws, argv, _repo = _waiting_initiative(tmp_path, "quarantined", approved_record=False)
    rc = main(argv)
    out = capsys.readouterr().out
    assert rc == 0
    assert "child waits on parent (quarantined)" in out.splitlines()
    assert "cox runs land" not in out
    assert _wait_for(ws / "runs" / "demo-1.pid")


def test_gather_to_assess_seam_survives_an_aware_now_with_no_stub_on_gather():
    """Regression for the naive-clock bug: `window_from` builds an aware
    window from ccusage's own ISO timestamps, and `assess` must accept an
    aware `now` without `gather` being stubbed at all."""
    blocks_json = {
        "blocks": [{
            "isActive": True,
            "startTime": "2024-01-01T00:00:00Z",
            "endTime": "2024-01-01T05:00:00Z",
            "costUSD": 5.0,
        }]
    }
    now = datetime.datetime(2024, 1, 1, 5, 0, 0, tzinfo=datetime.UTC)
    window = usage_window.window_from(blocks_json, [], now)
    result = pacing.assess(window, usage_window.DEFAULT_POLICY, now)
    assert result.verdict == "go"
    assert result.reason == "window is unmeasured: no usable ceiling_usd; reporting pace only"


def test_launch_refuses_when_the_provider_profile_does_not_parse_to_a_mapping(tmp_path, capsys):
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "idea.md"
    idea.write_text("---\nrepo: git@example.com:acme/widget.git\n---\n\nbody\n")
    provider = tmp_path / "list.yaml"
    provider.write_text("- a\n- b\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws, provider_profile=provider)

    rc = main([
        "route", "launch", "decompose",
        "--profile", str(profile),
        "--idea", str(idea),
        "--initiative-id", "fix-thing",
        "--tier-ceiling", "standard",
    ])
    out = capsys.readouterr().out
    assert rc == 2
    assert "provider profile" in out
    assert not (ws / "runs" / "fix-thing-1.pid").exists()


def test_route_groups_prints_the_latest_dated_file(tmp_path, capsys):
    ws = tmp_path / "workspace"
    groups_dir = ws / "plans" / "intake-groups"
    groups_dir.mkdir(parents=True)
    (groups_dir / "2026-09-01.md").write_text("older\n")
    (groups_dir / "2026-09-08.md").write_text("newer\n")
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: acme\nworkspace_dir: {ws}\n")

    rc = main(["route", "groups", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == f"{groups_dir / '2026-09-08.md'}\n"


def test_route_groups_with_no_groups_prints_no_groups_filed(tmp_path, capsys):
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: acme\nworkspace_dir: {ws}\n")

    rc = main(["route", "groups", "--profile", str(profile)])
    out = capsys.readouterr().out
    assert rc == 0
    assert out == "no groups filed\n"


def _pull_setup(tmp_path, monkeypatch, listing, *, extra=(), mark_argv=None):
    from types import SimpleNamespace

    from agent_tools import sources

    def list_argv(_config, repo):
        return ["echo", json.dumps([raw for raw in listing if raw["repo"] == repo] + list(extra if repo == "a/b" else ()))]

    fake = SimpleNamespace(**vars(sources.FakeAdapter(listing)), list_argv=list_argv)
    fake.mark_argv = mark_argv or fake.mark_argv
    monkeypatch.setattr(sources, "adapter_for", lambda _name: fake)
    profile, ws = _write_file_profile(tmp_path)
    with profile.open("a") as f:
        f.write(f'sources: {{"github": {{"repos": ["a/b", "x/y"]}}}}\nrepo_map: {{"a/b": "{_widget(tmp_path)}"}}\n')
    return profile, ws


def _issue(link, repo="a/b"):
    return {"title": "Fix it", "body": "b", "repo": repo, "link": link}


def test_pull_with_no_candidates_writes_nothing_and_says_so(tmp_path, monkeypatch, capsys):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [])
    rc = main(["route", "pull", "--profile", str(profile)])
    assert rc == 0
    assert capsys.readouterr().out == "routing: pull wrote nothing: no eligible candidates\n"
    assert not (ws / "intake").exists()


def test_a_second_pull_over_the_same_link_writes_nothing(tmp_path, monkeypatch, capsys):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1")])
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    [written] = (ws / "intake").glob("*.md")
    assert 'link: "https://x/1"' in written.read_text(encoding="utf-8")
    capsys.readouterr()
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    assert capsys.readouterr().out == "routing: pull wrote nothing: no eligible candidates\n"
    assert list((ws / "intake").glob("*.md")) == [written]


def test_pull_refuses_an_unmapped_repo_by_name_and_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/2", repo="x/y")])
    rc = main(["route", "pull", "--profile", str(profile), "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "'Fix it' (https://x/2): repo x/y has no mapping in the profile" in out
    assert not (ws / "intake").exists()


def test_a_pull_after_the_intake_file_is_decomposed_writes_nothing(tmp_path, monkeypatch, capsys):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1")])
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    [written] = (ws / "intake").glob("*.md")
    assert main(["route", "file", "--profile", str(profile), "--from-intake", str(written)]) == 0
    assert list((ws / "intake").glob("*.md")) == []
    capsys.readouterr()
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    assert capsys.readouterr().out == "routing: pull wrote nothing: no eligible candidates\n"
    assert list((ws / "intake").glob("*.md")) == []


def _hold(monkeypatch, rows):
    monkeypatch.setattr(run_store, "read_queue", lambda runs_dir, initiative=None, kind=None: rows)


def test_a_row_holding_the_same_number_in_another_repo_does_not_stop_a_pull(tmp_path, monkeypatch):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1")])
    _hold(monkeypatch, [{"issue_number": 1, "initiative": "i", "task_id": "t", "link": "https://github.com/o/other/issues/1"}])
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    assert len(list((ws / "intake").glob("*.md"))) == 1


def test_a_row_holding_the_same_repo_and_number_skips_the_candidate_and_the_dry_run_names_it(tmp_path, monkeypatch, capsys):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1")])
    _hold(monkeypatch, [{"issue_number": 1, "initiative": "init", "task_id": "task-9", "repo": _widget(tmp_path)}])
    assert main(["route", "pull", "--profile", str(profile), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would skip https://x/1: already held by init/task-9" in out
    assert "pull wrote nothing" in out
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    assert capsys.readouterr().out == "routing: pull wrote nothing: no eligible candidates\n"
    assert not (ws / "intake").exists()


def test_a_row_with_an_issue_number_and_no_resolvable_repo_skips_nothing(tmp_path, monkeypatch):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1")])
    _hold(monkeypatch, [{"issue_number": 1, "initiative": "i", "task_id": "t", "repo": "/nowhere/mapped"}])
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    assert len(list((ws / "intake").glob("*.md"))) == 1


_APPEND_ARGS = "import sys; open(sys.argv[1], 'a').write(' '.join(sys.argv[2:]) + chr(10))"


def test_pull_marks_each_written_file_and_a_failed_mark_exits_2_naming_the_link(tmp_path, monkeypatch, capsys):
    log = tmp_path / "marks.log"
    mark = lambda ref, rel: [sys.executable, "-c", _APPEND_ARGS, str(log), ref.link, rel]  # noqa: E731
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1")], mark_argv=mark)
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    [written] = (ws / "intake").glob("*.md")
    assert log.read_text() == f"https://x/1 intake/{written.name}\n"

    failing = tmp_path / "failing"
    failing.mkdir()
    fail = lambda _ref, _rel: [sys.executable, "-c", "raise SystemExit(3)"]  # noqa: E731
    profile, ws = _pull_setup(failing, monkeypatch, [_issue("https://x/9")], mark_argv=fail)
    capsys.readouterr()
    assert main(["route", "pull", "--profile", str(profile)]) == 2
    assert "marking https://x/9 failed (exit 3)" in capsys.readouterr().out


@pytest.mark.usefixtures("board_store")
def test_one_pull_files_an_intake_issue_and_reviews_then_marks_a_review_pr_under_the_pull_profile(tmp_path, monkeypatch):
    from pathlib import Path

    from agent_tools import cli

    issue = {"title": "Fix it", "body": "b", "labels": [{"name": "intake"}], "url": "https://github.com/acme/widgets/issues/1", "repository": {"nameWithOwner": "acme/widgets"}}
    listings = {
        ("gh", "issue"): json.dumps([issue]),
        ("gh", "pr", "list"): (Path(__file__).parent / "fixtures" / "gh" / "pr-list.json").read_text(encoding="utf-8"),
    }
    ran: list[list[str]] = []

    def run(argv):
        ran.append(argv)
        return 0, next((out for prefix, out in listings.items() if tuple(argv[: len(prefix)]) == prefix), ""), ""

    monkeypatch.setattr(cli, "_run_argv", run)
    profile, ws = _write_file_profile(tmp_path)
    with profile.open("a") as f:
        f.write('sources: {"github": {"repos": ["acme/widgets"]}}\nrepo_map: {"acme/widgets": "tools"}\n')

    assert main(["route", "pull", "--profile", str(profile)]) == 0
    [written] = (ws / "intake").glob("*.md")
    assert 'link: "https://github.com/acme/widgets/issues/1"' in written.read_text(encoding="utf-8")
    pr = "https://github.com/acme/widgets/pull/21"
    # The store is the board, so the pull ends by listing the source's taken tickets for its sync; the review and
    # its mark are the two calls before that.
    assert ran[-1][:7] == ["gh", "issue", "list", "--repo", "acme/widgets", "--label", "intake:taken"]
    assert ran[-3:-1] == [
        ["cox", "runs", "review", "--pr", pr, "--profile", str(profile)],
        ["gh", "pr", "edit", "21", "--repo", "acme/widgets", "--remove-label", "review", "--add-label", "review:taken"],
    ]


def test_two_issues_on_one_path_file_the_first_and_refuse_the_second_by_link(tmp_path, monkeypatch, capsys):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1"), _issue("https://x/2")])
    assert main(["route", "pull", "--profile", str(profile)]) == 2
    assert "'Fix it' (https://x/2): intake/" in capsys.readouterr().out
    [written] = (ws / "intake").glob("*.md")
    assert 'link: "https://x/1"' in written.read_text(encoding="utf-8")


def test_an_unreadable_listing_entry_is_named_and_the_rest_are_filed(tmp_path, monkeypatch, capsys):
    profile, ws = _pull_setup(tmp_path, monkeypatch, [_issue("https://x/1")], extra=[{"title": "broken"}])
    assert main(["route", "pull", "--profile", str(profile)]) == 2
    assert "skipping unreadable listing entry broken: KeyError" in capsys.readouterr().out
    assert len(list((ws / "intake").glob("*.md"))) == 1


def test_pull_unwraps_an_adapter_listing_and_hands_token_env_to_a_mark_that_asks(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_tools import sources

    log = tmp_path / "marks.log"
    wrapped = lambda _config, repo: ["echo", json.dumps({"data": [_issue("https://x/1")] if repo == "a/b" else []})]  # noqa: E731
    mark = lambda ref, rel, token_env: [sys.executable, "-c", _APPEND_ARGS, str(log), ref.link, rel, token_env]  # noqa: E731
    fake = SimpleNamespace(**{
        **vars(sources.FakeAdapter([_issue("https://x/1")])),
        "list_argv": wrapped, "unwrap": lambda payload, _repo: payload["data"],
        "MARK_NEEDS_TOKEN_ENV": True, "mark_argv": mark,
    })
    monkeypatch.setattr(sources, "adapter_for", lambda _name: fake)
    profile, ws = _write_file_profile(tmp_path)
    with profile.open("a") as f:
        f.write('sources: {"github": {"repos": ["a/b"], "token_env": "ACME_TOKEN"}}\nrepo_map: {"a/b": "tools"}\n')
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    [written] = (ws / "intake").glob("*.md")
    assert log.read_text() == f"https://x/1 intake/{written.name} ACME_TOKEN\n"


def _folder_profile(tmp_path, *, github=False):
    drop = tmp_path / "drop"
    drop.mkdir()
    profile, ws = _write_file_profile(tmp_path)
    blocks = {"folder": {"repos": [str(drop)]}, **({"github": {"repos": ["a/b"]}} if github else {})}
    with profile.open("a") as f:
        f.write(f"sources: {json.dumps(blocks)}\nrepo_map: {json.dumps({str(drop): 'tools', 'a/b': 'tools'})}\n")
    return profile, ws, drop


def test_a_folder_pull_files_each_dropped_file_and_moves_it_to_done(tmp_path):
    profile, ws, drop = _folder_profile(tmp_path)
    (drop / "dark-mode.md").write_text("# Add a dark mode\nUsers want it.\n")
    assert main(["route", "pull", "--profile", str(profile), "--source", "folder"]) == 0
    [written] = (ws / "intake").glob("*.md")
    text = written.read_text(encoding="utf-8")
    assert "title: \"Add a dark mode\"" in text or "title: Add a dark mode" in text
    assert "repo: tools" in text and "source: folder" in text and "Users want it." in text
    assert not (drop / "dark-mode.md").exists()
    assert (drop / "done" / "dark-mode.md").exists()


def test_a_bare_pull_reads_every_configured_source_naming_each_that_wrote_nothing(tmp_path, monkeypatch, capsys):
    from agent_tools import cli

    profile, ws, drop = _folder_profile(tmp_path, github=True)
    (drop / "a.md").write_text("# From the folder\n")
    real_run = cli._run_argv
    monkeypatch.setattr(cli, "_run_argv", lambda argv: (0, "[]", "") if argv[0] == "gh" else real_run(argv))
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "routing: pull wrote nothing from github: no eligible candidates\n" in out
    assert "wrote nothing from folder" not in out
    assert len(list((ws / "intake").glob("*.md"))) == 1


def test_a_bare_pull_with_no_sources_says_so(tmp_path, capsys):
    profile, _ws = _write_file_profile(tmp_path)
    assert main(["route", "pull", "--profile", str(profile)]) == 2
    assert capsys.readouterr().out == "routing: no sources in the profile\n"


def _edit_remove_workspace(tmp_path, monkeypatch, rows, lanes=()):
    """A workspace under tmp_path with `runs/` beside it; the queue reads `rows`, the lease store holds `lanes`,
    and the returned list collects every row upserted."""
    (tmp_path / "runs").mkdir()
    upserts = []
    monkeypatch.setattr("agent_tools.cli._runs_dir_for_land", lambda a: (tmp_path / "runs", None))
    monkeypatch.setattr(run_store, "read_queue", lambda runs_dir, initiative=None, kind=None: rows)
    monkeypatch.setattr(run_store, "upsert_row", lambda runs_dir, row: upserts.append(row) or True)
    monkeypatch.setattr(run_store, "live_lanes", lambda runs_dir, now: list(lanes))
    return upserts


def test_route_edit_on_an_intake_exits_0_and_prints_the_diff(tmp_path, monkeypatch, capsys):
    row = {"kind": "intake", "initiative": "intake", "task_id": "fix-it", "state": "queued", "extra": {}}
    _edit_remove_workspace(tmp_path, monkeypatch, [row])
    (tmp_path / "intake").mkdir()
    (tmp_path / "intake" / "fix-it.md").write_text("---\nid: fix-it\ntitle: Old\nrepo: r\n---\n\nBody\n", encoding="utf-8")
    assert main(["route", "edit", "fix-it", "--title", "New"]) == 0
    assert "-title: Old\n+title: New\n" in capsys.readouterr().out


def test_route_edit_pr_flag_reaches_apply_edit_through_the_real_argparse_table(tmp_path, monkeypatch, capsys):
    from agent_tools import route_edit

    _edit_remove_workspace(tmp_path, monkeypatch, [])
    seen = []
    monkeypatch.setattr(route_edit, "apply_edit", lambda *a, **k: seen.append(k) or route_edit.EditResult("", route_edit.DONE))
    url = "https://github.com/o/r/pull/9"
    assert main(["route", "edit", "t1", "--state", "done", "--pr", url]) == 0
    assert (seen[0]["state"], seen[0]["pr"]) == ("done", url)
    assert main(["route", "edit", "t1", "--state", "done"]) == 0
    assert seen[1]["pr"] is None


def test_route_remove_on_a_remote_live_run_exits_2_and_names_the_stop(tmp_path, monkeypatch, capsys):
    lane = run_store.Lane("demo-1", "host-b", "2026-10-05T11:00:00Z", "2026-10-05T11:59:00Z")
    rows = [{"kind": "task", "initiative": "demo", "task_id": "a", "state": "ready"}]
    _edit_remove_workspace(tmp_path, monkeypatch, rows, lanes=[lane])
    assert not list((tmp_path / "runs").glob("*.pid"))
    assert main(["route", "remove", "demo", "--reason", "stale"]) == 2
    assert "cox runs stop demo-1" in capsys.readouterr().out


def _remove_demo_with_live_runs(tmp_path, monkeypatch, initiative, launched):
    """Remove `initiative` while the runs in `launched` (run to its recorded initiative; no key means no record) are live."""
    lanes = [run_store.Lane(run, "host-b", "2026-10-05T11:00:00Z", "2026-10-05T11:59:00Z") for run in launched]
    rows = [{"kind": "task", "initiative": initiative, "task_id": "a", "state": "ready"}]
    _edit_remove_workspace(tmp_path, monkeypatch, rows, lanes=lanes)
    for run, recorded in launched.items():
        if recorded != "unrecorded":
            # a lane held by another host leaves `.remote.json` here, which is what `route launch --on` writes
            record = {"host": "host-b", "launched_at": "t", "initiative": recorded}
            (tmp_path / "runs" / f"{run}.remote.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "work" / initiative / "1-build").mkdir(parents=True)
    (tmp_path / "work" / initiative / "initiative.md").write_text("---\ntitle: T\ndraft: false\n---\nProse\n", encoding="utf-8")
    (tmp_path / "work" / initiative / "1-build" / "a.md").write_text("---\nstate: ready\n---\nA\n", encoding="utf-8")
    return main(["route", "remove", initiative, "--reason", "stale"])


@pytest.mark.parametrize("run, recorded", [("other-1", "other"), ("cos-1", None), ("demo-3", "demo-x")])
def test_route_remove_ignores_a_live_run_recorded_on_another_initiative_or_none(tmp_path, monkeypatch, capsys, run, recorded):
    assert _remove_demo_with_live_runs(tmp_path, monkeypatch, "demo", {run: recorded}) == 0
    assert "cox runs stop" not in capsys.readouterr().out


@pytest.mark.parametrize("run", ["demo-retry", "foo-1", "demo-2"])
def test_route_remove_refuses_for_a_run_recorded_on_it_whatever_the_run_id(tmp_path, monkeypatch, capsys, run):
    assert _remove_demo_with_live_runs(tmp_path, monkeypatch, "demo", {run: "demo"}) == 2
    assert f"cox runs stop {run}" in capsys.readouterr().out


def test_route_remove_refuses_for_a_live_run_with_no_launched_record(tmp_path, monkeypatch, capsys):
    assert _remove_demo_with_live_runs(tmp_path, monkeypatch, "demo", {"other-1": "unrecorded"}) == 2
    assert "cox runs stop other-1" in capsys.readouterr().out


def test_route_remove_refuses_when_the_recorded_initiative_is_not_a_string(tmp_path, monkeypatch, capsys):
    assert _remove_demo_with_live_runs(tmp_path, monkeypatch, "demo", {"other-1": 7}) == 2
    assert "cox runs stop other-1" in capsys.readouterr().out


def test_route_remove_reads_the_initiative_from_a_local_launched_record(tmp_path, monkeypatch, capsys):
    (tmp_path / "work" / "demo" / "1-build").mkdir(parents=True)
    (tmp_path / "work" / "demo" / "initiative.md").write_text("---\ntitle: T\ndraft: false\n---\nProse\n", encoding="utf-8")
    (tmp_path / "work" / "demo" / "1-build" / "a.md").write_text("---\nstate: ready\n---\nA\n", encoding="utf-8")
    rows = [{"kind": "task", "initiative": "demo", "task_id": "a", "state": "ready"}]
    _edit_remove_workspace(tmp_path, monkeypatch, rows, lanes=[run_store.Lane("other-1", "h", "2026-10-05T11:00:00Z", "2026-10-05T11:59:00Z")])
    (tmp_path / "runs" / "other-1.launched.json").write_text(json.dumps({"initiative": "other", "at": "t"}), encoding="utf-8")
    assert main(["route", "remove", "demo", "--reason", "stale"]) == 0


def test_route_remove_of_a_hyphenated_initiative_refuses_only_for_its_own_run(tmp_path, monkeypatch, capsys):
    assert _remove_demo_with_live_runs(tmp_path, monkeypatch, "demo-x", {"demo-x-2": "demo-x", "demo-3": "demo"}) == 2
    out = capsys.readouterr().out
    assert "cox runs stop demo-x-2" in out
    assert "demo-3" not in out


def _edit_demo_with_live_runs(tmp_path, monkeypatch, initiative, launched):
    """Edit `initiative`'s title while the runs in `launched` (run to its recorded initiative; "unrecorded" means no record) are live."""
    lanes = [run_store.Lane(run, "host-b", "2026-10-05T11:00:00Z", "2026-10-05T11:59:00Z") for run in launched]
    rows = [{"kind": "task", "initiative": initiative, "task_id": "a", "state": "ready"}]
    _edit_remove_workspace(tmp_path, monkeypatch, rows, lanes=lanes)
    for run, recorded in launched.items():
        if recorded != "unrecorded":
            record = {"host": "host-b", "launched_at": "t", "initiative": recorded}
            (tmp_path / "runs" / f"{run}.remote.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "work" / initiative / "1-build").mkdir(parents=True)
    (tmp_path / "work" / initiative / "initiative.md").write_text("---\ntitle: T\ndraft: false\n---\nProse\n", encoding="utf-8")
    (tmp_path / "work" / initiative / "1-build" / "a.md").write_text("---\nstate: ready\n---\nA\n", encoding="utf-8")
    return main(["route", "edit", initiative, "--title", "New"])


def _initiative_title_line(tmp_path, initiative):
    return (tmp_path / "work" / initiative / "initiative.md").read_text(encoding="utf-8").splitlines()[1]


@pytest.mark.parametrize("run, recorded", [("other-1", "other"), ("cos-1", None), ("demo-3", "demo-x")])
def test_route_edit_ignores_a_live_run_recorded_on_another_initiative_or_none(tmp_path, monkeypatch, capsys, run, recorded):
    assert _edit_demo_with_live_runs(tmp_path, monkeypatch, "demo", {run: recorded}) == 0
    assert "is live on this initiative" not in capsys.readouterr().out
    assert _initiative_title_line(tmp_path, "demo") == "title: New"


@pytest.mark.parametrize("run", ["demo-retry", "foo-1", "demo-2"])
def test_route_edit_refuses_for_a_run_recorded_on_it_whatever_the_run_id(tmp_path, monkeypatch, capsys, run):
    assert _edit_demo_with_live_runs(tmp_path, monkeypatch, "demo", {run: "demo"}) == 2
    out = capsys.readouterr().out
    assert run in out and "is live on this initiative" in out
    assert _initiative_title_line(tmp_path, "demo") == "title: T"


@pytest.mark.parametrize("initiative, run, recorded", [("demo", "demo-x-2", "demo-x"), ("demo-x", "demo-3", "demo")])
def test_route_edit_of_a_prefix_sharing_initiative_is_not_blocked_by_the_other(tmp_path, monkeypatch, capsys, initiative, run, recorded):
    assert _edit_demo_with_live_runs(tmp_path, monkeypatch, initiative, {run: recorded}) == 0
    assert _initiative_title_line(tmp_path, initiative) == "title: New"


def test_route_edit_of_a_hyphenated_initiative_refuses_only_for_its_own_run(tmp_path, monkeypatch, capsys):
    assert _edit_demo_with_live_runs(tmp_path, monkeypatch, "demo-x", {"demo-x-2": "demo-x", "demo-3": "demo"}) == 2
    out = capsys.readouterr().out
    assert "demo-x-2" in out
    assert "demo-3" not in out


@pytest.mark.parametrize("recorded", ["unrecorded", 7])
def test_route_edit_refuses_for_a_live_run_with_no_usable_record(tmp_path, monkeypatch, capsys, recorded):
    assert _edit_demo_with_live_runs(tmp_path, monkeypatch, "demo", {"other-1": recorded}) == 2
    out = capsys.readouterr().out
    assert "other-1" in out and "is live on this initiative" in out
    assert _initiative_title_line(tmp_path, "demo") == "title: T"


def test_route_remove_of_an_intake_moves_it_and_marks_its_row_done(tmp_path, monkeypatch):
    row = {"kind": "intake", "initiative": "intake", "task_id": "idea", "state": "queued", "extra": {}}
    upserts = _edit_remove_workspace(tmp_path, monkeypatch, [row])
    (tmp_path / "intake").mkdir()
    (tmp_path / "intake" / "idea.md").write_text("---\ntitle: Idea\n---\nBody\n", encoding="utf-8")
    assert main(["route", "remove", "idea", "--reason", "stale", "--by", "operator"]) == 0
    assert (tmp_path / "intake" / "done" / "idea.md").is_file()
    assert [(r["initiative"], r["task_id"], r["state"]) for r in upserts] == [("intake", "idea", "done")]


def test_route_requeue_of_an_empty_initiative_exits_0(tmp_path, monkeypatch, capsys):
    rows = [
        {"kind": "intake", "initiative": "intake", "task_id": "idea", "state": "decomposed", "extra": {"initiative": "demo"}},
        {"kind": "initiative", "initiative": "demo", "task_id": "demo", "state": "ready", "extra": {}},
    ]
    _edit_remove_workspace(tmp_path, monkeypatch, rows)
    written = []
    monkeypatch.setattr(run_store, "upsert_row_detail", lambda runs_dir, row: written.append(row) and None)
    assert main(["route", "requeue", "demo"]) == 0
    assert [(r["task_id"], r["state"]) for r in written] == [("idea", "queued"), ("demo", "dropped")]
    assert capsys.readouterr().out == "requeue: intake idea queued, initiative demo dropped\n"


def test_route_requeue_of_an_unknown_id_exits_2(tmp_path, monkeypatch, capsys):
    _edit_remove_workspace(tmp_path, monkeypatch, [])
    assert main(["route", "requeue", "nope"]) == 2
    assert capsys.readouterr().out.startswith("requeue: refused: no intake or initiative named nope")


def _lint_world(
    tmp_path, surfaces, *, home="coxswain-tools", home_files=("agent_tools/a.py",), others=None, body="Add the flag."
):
    """`(initiative_dir, repo)`: one ticket naming `surfaces`, a `home` repo holding `home_files`,
    and sibling repos from `others` ({name: files}). Plain directories: `read_checkout` walks them."""
    repos = {home: home_files, **(others or {})}
    for name, files in repos.items():
        for rel in files:
            (tmp_path / name / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name / rel).write_text("x\n")
    phase = tmp_path / "work" / "demo" / "p1"
    phase.mkdir(parents=True)
    (phase / "t1.md").write_text(
        f"---\nid: t1\ntitle: One\nphase: p1\nstate: ready\nsurfaces: [{', '.join(surfaces)}]\n---\n{body}\n",
    )
    return tmp_path / "work" / "demo", tmp_path / home


def _lint(initiative_dir, repo, capsys):
    rc = main(["route", "lint", str(initiative_dir), "--repo", str(repo)])
    return rc, capsys.readouterr().out


def test_route_lint_fails_an_unmarked_surface_missing_from_the_repo(tmp_path, capsys):
    initiative_dir, repo = _lint_world(tmp_path, ["agent_tools/b.py"])
    rc, out = _lint(initiative_dir, repo, capsys)
    assert rc == 2
    assert "t1 surface_missing: t1 surfaces agent_tools/b.py, which is not in the repository" in out


def test_route_lint_fails_a_new_marked_surface_that_already_exists(tmp_path, capsys):
    initiative_dir, repo = _lint_world(tmp_path, ["agent_tools/a.py (new)"])
    rc, out = _lint(initiative_dir, repo, capsys)
    assert rc == 2
    assert "t1 surface_exists: t1 marks agent_tools/a.py as new, but it already exists" in out


def test_route_lint_names_the_second_repository_for_a_surface_under_its_directory(tmp_path, capsys):
    initiative_dir, repo = _lint_world(tmp_path, ["harness/y.py"], others={"coxswain-graphs": ["harness/x.py"]})
    rc, out = _lint(initiative_dir, repo, capsys)
    assert rc == 2
    assert "t1 surface_wrong_repo: t1 surfaces harness/y.py, which lives in coxswain-graphs" in out


def test_route_lint_passes_a_ticket_whose_surfaces_exist_or_are_marked_new(tmp_path, capsys):
    initiative_dir, repo = _lint_world(tmp_path, ["agent_tools/a.py", "agent_tools/b.py (new)"])
    assert _lint(initiative_dir, repo, capsys) == (0, "")


def test_route_lint_refuses_chair_nope_in_the_task_rule_detail_fix_line_coupling_uses(tmp_path, capsys):
    # The decompose gate lives in graphs/delivery/initiative_decompose.py, outside this repo (work-shape.md §3).
    # This pins the exit code and the full `task rule: detail -> fix` line a caller reads, the shape coupling prints.
    initiative_dir, repo = _lint_world(tmp_path, ["agent_tools/chair_nope.py"])
    rc, out = _lint(initiative_dir, repo, capsys)
    assert (rc, out.splitlines()) == (2, [
        "t1 surface_missing: t1 surfaces agent_tools/chair_nope.py, which is not in the repository"
        " -> add '(new)' after the path if the task creates it, otherwise correct the path",
    ])


def test_route_lint_reads_no_other_repo_for_an_unregistered_home(tmp_path, capsys):
    # cross_repo stands down for a repo basename outside _REPO_ROOTS; the surface check does too.
    initiative_dir, repo = _lint_world(
        tmp_path, ["core/x.py (new)"], home="widgets", home_files=("src/a.py",),
        others={"coxswain-cartridges": ["core/a.py"]},
    )
    assert _lint(initiative_dir, repo, capsys) == (0, "")


def test_route_lint_reads_only_the_home_repo_when_every_surface_is_under_its_own_tops(tmp_path, monkeypatch, capsys):
    initiative_dir, repo = _lint_world(tmp_path, ["agent_tools/a.py"], others={"coxswain-graphs": ["harness/x.py"]})
    real = checkout_module.read_checkout
    read = []
    monkeypatch.setattr(checkout_module, "read_checkout", lambda path: read.append(Path(path)) or real(path))
    assert _lint(initiative_dir, repo, capsys) == (0, "")
    assert read == [repo]


@pytest.mark.parametrize("kind", ["missing", "empty", "unreadable"])
def test_route_lint_output_is_unchanged_when_the_repo_lists_no_files(tmp_path, monkeypatch, capsys, kind):
    if kind == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads a mode-000 directory")
    body = "Add the flag.\nDone when `cox route lint` exits 0."
    initiative_dir, _ = _lint_world(tmp_path, ["agent_tools/chair_nope.py"], body=body)
    repo = tmp_path / "repo"
    if kind != "missing":
        repo.mkdir()
    if kind == "unreadable":
        (repo / "agent_tools").mkdir()
        (repo / "agent_tools" / "a.py").write_text("x\n")
        repo.chmod(0o000)
    try:
        after = _lint(initiative_dir, repo, capsys)
        monkeypatch.setattr("agent_tools.cli._lint_checkout", lambda repo, items: None)
        before = _lint(initiative_dir, repo, capsys)
    finally:
        if kind == "unreadable":
            repo.chmod(0o755)
    assert after == before
    assert after[0] == 0 and " grant: " in after[1] and "surface_" not in after[1]


def test_file_refuses_body_text_passed_where_a_path_belongs_without_echoing_it(tmp_path, capsys):
    profile, ws = _write_file_profile(tmp_path)
    text = "A long ticket body\n\nwith paragraphs, passed as --body by mistake."
    rc = main(["route", "file", "--profile", str(profile), "--repo", _widget(tmp_path), "--title", "Fix it", "--body", text])
    out = capsys.readouterr().out
    assert rc == 2
    assert "--body takes a file path, or - for stdin, not the text itself" in out
    assert "with paragraphs" not in out
    assert not (ws / "work").exists() or not any((ws / "work").iterdir())


def test_status_reads_a_live_pid_whose_lease_another_run_holds_as_fenced(tmp_path, capsys):
    profile, ws = _write_runs_workspace(tmp_path)
    (ws / "runs" / "fx-3.pid").write_text(str(os.getpid()))  # answers, but the fx lease belongs to fx-9
    (ws / "runs" / "fx-4.pid").write_text("999999999")  # a dead pid still reads exited
    leases_table(ws / "runs", ("runs:fx", "fx-9", _LIVE, _BEAT))
    assert main(["route", "status", "--profile", str(profile), "--json"]) == 0
    rows = {row["id"]: row for row in json.loads(capsys.readouterr().out)}
    assert (rows["fx-3"]["state"], rows["fx-3"]["fenced"]) == ("fenced", True)
    assert (rows["fx-4"]["state"], rows["fx-4"]["fenced"]) == ("exited", False)


# -- the lint and launch merge goes through the store -------------------------------------------------------


def _ticket_file(initiative_dir, phase, task_id, surface, needs=()):
    path = initiative_dir / phase / f"{task_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nid: {task_id}\ntitle: {task_id.upper()}\nphase: {phase}\nstate: ready\nsurfaces: [{surface}]\n"
        f"needs: [{', '.join(needs)}]\n---\n{task_id} body\n"
    )
    return path


def _merge(initiative_dir, runs_dir):
    with cli._merging_into(runs_dir):
        return cli._merge_initiative_tickets(initiative_dir)


def _merge_world(tmp_path, monkeypatch, *, up=True, refuse=(), head=True, seeded=(), lose=()):
    """A workspace with initiative `demo` and a fake store that keeps what the real one keeps: rows by (kind, task_id).
    Returns the initiative dir, the rows, and the `record_written_paths` calls as `(workspace, [(path, text then)])`."""
    initiative_dir = tmp_path / "workspace" / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    rows = {("task", name): {"kind": "task", "initiative": "demo", "task_id": name, "extra": {}} for name in seeded}
    if head:
        rows[("initiative", "demo")] = {"kind": "initiative", "initiative": "demo", "task_id": "demo", "extra": {}}
    baselines = []

    runs = tmp_path / "workspace" / "runs"  # the store lives here; a call naming another directory finds nothing

    alive = [up]  # a row named in `lose` takes the store down when it is upserted

    def upsert(runs_dir, row):
        if not alive[0] or Path(runs_dir) != runs:
            return "harness python not found"
        if row["task_id"] in lose:
            alive[0] = False
            return "gone"
        if row["task_id"] in refuse:
            return "boom"
        rows[(row["kind"], row["task_id"])] = row
        return ""

    def read_queue(runs_dir, initiative=None, kind=None):
        return [r for r in rows.values() if alive[0] and Path(runs_dir) == runs and r["initiative"] == initiative and kind in (None, r["kind"])]

    monkeypatch.setattr(run_store, "upsert_row_detail", upsert)
    monkeypatch.setattr(run_store, "read_queue", read_queue)
    monkeypatch.setattr(
        "agent_tools.queue_export.record_written_paths",
        lambda ws, paths: baselines.append((ws, [(Path(p), Path(p).read_text()) for p in paths])),
    )
    return initiative_dir, rows, baselines


def test_merge_goes_to_the_store_first_and_the_files_agree_with_it(tmp_path, monkeypatch, capsys):
    initiative_dir, rows, baselines = _merge_world(tmp_path, monkeypatch)
    t1 = _ticket_file(initiative_dir, "p1", "t1", "agent_tools/x.py")
    t2 = _ticket_file(initiative_dir, "p1", "t2", "agent_tools/x.py")

    assert [item["id"] for item in _merge(initiative_dir, tmp_path / "workspace" / "runs")] == ["t1"]

    assert capsys.readouterr().out == "merged: t1 + t2 -> t1 (shared agent_tools/x.py)\n"
    assert rows[("task", "t1")]["title"] == "T1; T2"
    assert (rows[("task", "t2")]["state"], rows[("task", "t2")]["extra"]["note"]) == ("dropped", "folded into t1")
    assert rows[("initiative", "demo")]["extra"]["events"] == [{"event": "tasks_merged", "into": "t1", "tasks": ["t1", "t2"]}]
    assert route.parse_frontmatter(t1.read_text())[0]["title"] == rows[("task", "t1")]["title"]
    assert route.parse_frontmatter(t2.read_text())[0]["state"] == rows[("task", "t2")]["state"]
    # The last baseline call follows the file writes, so it holds the merged text, under the absolute workspace.
    last_workspace, last_paths = baselines[-1]
    assert last_workspace == tmp_path / "workspace"
    assert [(path, "state: dropped" in text) for path, text in last_paths] == [(t1.resolve(), False), (t2.resolve(), True)]
    assert "title: T1; T2" in last_paths[0][1]


def test_a_relative_initiative_dir_still_records_absolute_baselines(tmp_path, monkeypatch):
    initiative_dir, _rows, baselines = _merge_world(tmp_path, monkeypatch)
    _ticket_file(initiative_dir, "p1", "t1", "agent_tools/x.py")
    _ticket_file(initiative_dir, "p1", "t2", "agent_tools/x.py")
    monkeypatch.chdir(tmp_path)

    _merge(Path("workspace/work/demo"), tmp_path / "workspace" / "runs")

    assert [path.is_absolute() for path, _ in baselines[-1][1]] == [True, True]
    assert "state: dropped" in baselines[-1][1][1][1]


@pytest.mark.parametrize(
    "seeded, notice",
    [
        ((), "routing: store unavailable, filing {path} without it"),
        (("t9",), "routing: the store has no row for initiative demo, filing {path} without it"),
    ],
    ids=["empty store, which reads as down", "task rows but no initiative row"],
)
def test_a_store_with_no_initiative_row_is_filed_to_the_files_and_names_the_cause(tmp_path, monkeypatch, capsys, seeded, notice):
    initiative_dir, rows, _ = _merge_world(tmp_path, monkeypatch, head=False, seeded=seeded)
    t1 = _ticket_file(initiative_dir, "p1", "t1", "agent_tools/x.py")
    t2 = _ticket_file(initiative_dir, "p1", "t2", "agent_tools/x.py")

    assert [item["id"] for item in _merge(initiative_dir, tmp_path / "workspace" / "runs")] == ["t1"]

    assert capsys.readouterr().out.splitlines() == [
        notice.format(path=t1.resolve()),
        notice.format(path=t2.resolve()),
        "merged: t1 + t2 -> t1 (shared agent_tools/x.py)",
    ]
    assert route.parse_frontmatter(t2.read_text())[0]["state"] == "dropped"
    assert sorted(task for kind, task in rows if kind == "task") == list(seeded)


def test_a_directory_that_is_not_the_workspaces_own_initiative_never_touches_the_store(tmp_path, monkeypatch, capsys):
    _, rows, _ = _merge_world(tmp_path, monkeypatch)
    outside = tmp_path / "copy" / "demo"  # same name as the stored initiative, but not workspace/work/demo
    t1 = _ticket_file(outside, "p1", "t1", "agent_tools/x.py")
    t2 = _ticket_file(outside, "p1", "t2", "agent_tools/x.py")
    stored = {key: dict(row) for key, row in rows.items()}

    _merge(outside, tmp_path / "workspace" / "runs")

    assert capsys.readouterr().out.splitlines() == [
        f"routing: {outside.resolve()} is not an initiative of the workspace {tmp_path / 'workspace'}; merging its files without the store",
        "merged: t1 + t2 -> t1 (shared agent_tools/x.py)",
    ]
    assert rows == stored
    assert route.parse_frontmatter(t2.read_text())[0]["state"] == "dropped"
    assert route.parse_frontmatter(t1.read_text())[0]["title"] == "T1; T2"


def test_a_store_that_goes_away_mid_pass_is_the_down_path_not_a_refusal(tmp_path, monkeypatch, capsys):
    initiative_dir, _rows, _ = _merge_world(tmp_path, monkeypatch, lose={"t2"})
    t1 = _ticket_file(initiative_dir, "p1", "t1", "agent_tools/x.py")
    t2 = _ticket_file(initiative_dir, "p1", "t2", "agent_tools/x.py")

    assert [item["id"] for item in _merge(initiative_dir, tmp_path / "workspace" / "runs")] == ["t1"]

    assert capsys.readouterr().out.splitlines() == [
        "routing: store refused task row t2: gone",
        f"routing: store unavailable, filing {t1.resolve()} without it",
        f"routing: store unavailable, filing {t2.resolve()} without it",
        "merged: t1 + t2 -> t1 (shared agent_tools/x.py)",
    ]
    assert route.parse_frontmatter(t2.read_text())[0]["state"] == "dropped"


def test_merge_with_no_store_still_writes_the_files_and_warns_once_per_file(tmp_path, monkeypatch, capsys):
    initiative_dir, rows, _ = _merge_world(tmp_path, monkeypatch, up=False)
    t1 = _ticket_file(initiative_dir, "p1", "t1", "agent_tools/x.py")
    t2 = _ticket_file(initiative_dir, "p1", "t2", "agent_tools/x.py")

    assert [item["id"] for item in _merge(initiative_dir, tmp_path / "workspace" / "runs")] == ["t1"]

    assert capsys.readouterr().out.splitlines() == [
        f"routing: store unavailable, filing {t1.resolve()} without it",
        f"routing: store unavailable, filing {t2.resolve()} without it",
        "merged: t1 + t2 -> t1 (shared agent_tools/x.py)",
    ]
    assert route.parse_frontmatter(t2.read_text())[0]["state"] == "dropped"
    assert list(rows) == [("initiative", "demo")]


def test_a_refused_merge_writes_no_file_and_the_merges_after_it_still_apply(tmp_path, monkeypatch, capsys):
    initiative_dir, rows, _ = _merge_world(tmp_path, monkeypatch, refuse={"t2"})
    first = [_ticket_file(initiative_dir, "p1", name, "agent_tools/x.py") for name in ("t1", "t2")]
    before = [path.read_text() for path in first]
    t3 = _ticket_file(initiative_dir, "p2", "t3", "agent_tools/y.py")
    t4 = _ticket_file(initiative_dir, "p2", "t4", "agent_tools/y.py")

    returned = _merge(initiative_dir, tmp_path / "workspace" / "runs")

    assert [item["id"] for item in returned] == ["t1", "t2", "t3"]
    assert capsys.readouterr().out.splitlines() == [
        "routing: store refused task row t2: boom",
        "refused: t1 + t2 -> t1",
        "merged: t3 + t4 -> t3 (shared agent_tools/y.py)",
    ]
    assert [path.read_text() for path in first] == before
    assert route.parse_frontmatter(t4.read_text())[0]["state"] == "dropped"
    assert route.parse_frontmatter(t3.read_text())[0]["title"] == "T3; T4"
    assert rows[("initiative", "demo")]["extra"]["events"] == [{"event": "tasks_merged", "into": "t3", "tasks": ["t3", "t4"]}]
    # The survivor row the store took before t2 was refused is rolled back, so the store agrees with the unmerged file.
    assert (rows[("task", "t1")]["title"], rows[("task", "t1")]["state"]) == ("T1", "ready")
    assert ("task", "t2") not in rows


def test_a_refusal_does_not_leak_its_needs_rewrite_into_the_merges_that_apply(tmp_path, monkeypatch, capsys):
    initiative_dir, rows, _ = _merge_world(tmp_path, monkeypatch, refuse={"t2"})
    _ticket_file(initiative_dir, "p1", "t1", "agent_tools/x.py")
    _ticket_file(initiative_dir, "p1", "t2", "agent_tools/x.py")
    t5 = _ticket_file(initiative_dir, "p2", "t5", "agent_tools/y.py", needs=["t2"])
    _ticket_file(initiative_dir, "p2", "t6", "agent_tools/y.py")
    _ticket_file(initiative_dir, "p3", "t7", "agent_tools/z.py", needs=["t6"])

    returned = {item["id"]: item for item in _merge(initiative_dir, tmp_path / "workspace" / "runs")}

    assert capsys.readouterr().out.splitlines() == [
        "routing: store refused task row t2: boom",
        "refused: t1 + t2 -> t1",
        "merged: t5 + t6 -> t5 (shared agent_tools/y.py)",
    ]
    # t2 was never folded into t1, so t5 still waits on t2 in the file, the store and the returned list alike.
    assert route.parse_frontmatter(t5.read_text())[0]["needs"] == ["t2"]
    assert rows[("task", "t5")]["needs"] == ["t2"]
    assert list(returned) == ["t1", "t2", "t5", "t7"]
    assert returned["t5"]["needs"] == ["t2"]
    assert returned["t7"]["needs"] == ["t5"]  # t6 was folded into t5, which did apply
    assert (returned["t1"]["state"], returned["t2"]["state"]) == ("ready", "ready")


def test_a_refused_event_rolls_the_accepted_rows_back_and_writes_no_file(tmp_path, monkeypatch, capsys):
    initiative_dir, rows, _ = _merge_world(tmp_path, monkeypatch, refuse={"demo"})
    files = [_ticket_file(initiative_dir, "p1", name, "agent_tools/x.py") for name in ("t1", "t2")]
    before = [path.read_text() for path in files]

    returned = _merge(initiative_dir, tmp_path / "workspace" / "runs")

    assert [item["id"] for item in returned] == ["t1", "t2"]
    assert capsys.readouterr().out.splitlines() == [
        "routing: store refused initiative row demo: boom",
        "refused: t1 + t2 -> t1",
    ]
    assert [path.read_text() for path in files] == before
    assert [(rows[("task", name)]["title"], rows[("task", name)]["state"]) for name in ("t1", "t2")] == [("T1", "ready"), ("T2", "ready")]


@pytest.mark.usefixtures("board_store")
def test_launch_takes_its_blockers_from_the_merge_result(tmp_path, monkeypatch, capsys):
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    initiative_dir = ws / "work" / "demo"
    initiative_dir.mkdir(parents=True)
    (initiative_dir / "initiative.md").write_text("---\nid: demo\ntitle: Demo\n---\n\nBody\n")
    repo = tmp_path / "repo"
    _init_repo(repo)
    profile = _write_launch_profile(tmp_path, _write_harness(tmp_path), ws)
    item = {"needs": [], "surfaces": []}
    merged = [
        {**item, "id": "a", "state": "blocked", "phase": "p1", "file": "p1/a.md"},
        {**item, "id": "b", "state": "ready", "phase": "p2", "file": "p2/b.md"},
    ]
    monkeypatch.setattr(cli, "_merge_initiative_tickets", lambda _d: merged)

    rc = main(["route", "launch", "epic", "--profile", str(profile), "--initiative", str(initiative_dir), "--repo", str(repo)])

    assert rc == 2
    assert "demo has a ready task behind blocked p1/a.md" in capsys.readouterr().out
