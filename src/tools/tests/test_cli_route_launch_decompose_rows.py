import json
import sys

import pytest
from test_route_cli import _unmeasured_window, _wait_for, _write_harness, _write_launch_profile

from agent_tools import cli, route, run_store, usage_window
from agent_tools.cli import main

INTAKE = {
    "kind": "intake", "initiative": "intake", "task_id": "fix-thing", "phase": "", "state": "queued",
    "needs": [], "title": "Fix thing", "surfaces": [], "body": "Body\n", "extra": {},
}
REPO = "git@example.com:acme/widget.git"
RESULT = {
    "phases": [{"id": "p1", "goal": "g1"}],
    "tasks": [{"id": "t1", "phase": "p1", "title": "T1", "body": "do one", "needs": [], "surfaces": ["a.py"]}],
}


@pytest.fixture(autouse=True)
def _no_usage_gather(monkeypatch):
    monkeypatch.setattr(usage_window, "gather", _unmeasured_window)


def _launch(tmp_path, monkeypatch, mode, intake_rows, edge, dry_run=False, extra=()):
    """Run `route launch decompose` over a fake store; return (exit code, upserted rows, harness dir, workspace)."""
    upserts = []
    monkeypatch.setattr("agent_tools.work_state.work_state_mode", lambda _provider: mode)
    monkeypatch.setattr(
        run_store, "read_queue",
        lambda runs_dir, initiative=None, kind=None: [r for r in intake_rows if kind in (None, r["kind"])] if kind else [],
    )
    monkeypatch.setattr(run_store, "upsert_row_detail", lambda runs_dir, row: upserts.append(row) or "")
    monkeypatch.setattr(cli, "_run_decompose_for_result", edge)
    harness_dir = _write_harness(tmp_path)
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True, exist_ok=True)
    (ws / "intake").mkdir(parents=True)
    idea = ws / "intake" / "fix-thing.md"
    idea.write_text(f"---\nid: fix-thing\ntitle: Fix thing\nrepo: {REPO}\n---\n\nBody\n")
    profile = _write_launch_profile(tmp_path, harness_dir, ws)
    argv = ["route", "launch", "decompose", "--profile", str(profile), "--idea", str(idea), "--initiative-id", "fix-thing"]
    argv += list(extra)
    code = main([*argv, "--dry-run"] if dry_run else argv)
    return code, upserts, harness_dir, ws


def test_a_free_run_id_names_the_decompose_run(tmp_path, monkeypatch):
    code, _, _, ws = _launch(tmp_path, monkeypatch, "files", [INTAKE], _must_not_run, extra=("--run-id", "fix-thing-7"))

    assert code == 0
    assert _wait_for(ws / "runs" / "fix-thing-7.pid")
    assert not (ws / "runs" / "fix-thing-1.pid").exists()


def test_a_taken_run_id_is_refused_and_starts_nothing(tmp_path, monkeypatch, capsys):
    ws = tmp_path / "workspace"
    (ws / "runs").mkdir(parents=True)
    (ws / "runs" / "fix-thing-7.log").write_text("earlier\n")

    code, _, _, _ = _launch(tmp_path, monkeypatch, "files", [INTAKE], _must_not_run, extra=("--run-id", "fix-thing-7"))

    assert code == 2
    assert not (ws / "runs" / "fix-thing-7.pid").exists()
    assert "fix-thing-7" in capsys.readouterr().out


def _must_not_run(*_args, **_kwargs):
    raise AssertionError("called")


def test_helper_is_true_only_for_a_real_store_run_here_with_an_intake_row():
    assert cli._decompose_via_rows("store", False, None, INTAKE) is True
    assert cli._decompose_via_rows("files", False, None, INTAKE) is False
    assert cli._decompose_via_rows("store", True, None, INTAKE) is False
    assert cli._decompose_via_rows("store", False, object(), INTAKE) is False
    assert cli._decompose_via_rows("store", False, None, None) is False


def test_detach_turns_the_rows_path_off_and_leaves_the_default_alone():
    assert cli._decompose_via_rows("store", False, None, INTAKE, detach=True) is False
    assert cli._decompose_via_rows("store", False, None, INTAKE) is True
    assert cli._decompose_via_rows("store", False, None, INTAKE, detach=False) is True


def test_detach_in_store_mode_starts_the_graph_and_returns_without_waiting(tmp_path, monkeypatch, capsys):
    started = []

    class _Proc:
        pid = 4242

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        started.append((argv, kwargs))
        return _Proc()

    monkeypatch.setattr(cli.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(cli, "_wait_for_exit", lambda *_a, **_k: None)
    monkeypatch.setattr(route, "decompose_into_rows", _must_not_run)

    code, upserts, _harness_dir, ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], _must_not_run, extra=("--detach",))

    runs = ws / "runs"
    out = capsys.readouterr().out
    assert (code, upserts) == (0, [])
    assert len(started) == 1 and started[0][1]["start_new_session"] is True
    assert (runs / "fix-thing-1.pid").read_text() == "4242"
    assert json.loads((runs / "fix-thing-1.launched.json").read_text())["initiative"] == "fix-thing"
    assert "run fix-thing-1" in out and f"pid {runs / 'fix-thing-1.pid'}" in out and f"log {runs / 'fix-thing-1.log'}" in out


def test_store_mode_writes_the_plan_as_rows_and_no_ticket_file(tmp_path, monkeypatch, capsys):
    seen = []

    def edge(argv, env, log_path, result_path, pid_path, **_kwargs):
        seen.append((argv, result_path))
        return 0, RESULT

    code, upserts, harness_dir, ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], edge)

    assert code == 0
    assert [(r["kind"], r["task_id"]) for r in upserts] == [
        ("initiative", "fix-thing"), ("task", "t1"), ("intake", "fix-thing"),
    ]
    assert upserts[-1]["extra"]["initiative"] == "fix-thing"
    argv, result_path = seen[0]
    assert argv[argv.index("--result-out") + 1] == str(result_path) == str(ws / "runs" / "fix-thing-1.result.json")
    assert "routing: wrote 3 rows for fix-thing" in capsys.readouterr().out
    assert not (ws / "work").exists()
    assert not (harness_dir / "recorded_argv.json").exists()


def test_store_mode_with_an_empty_plan_writes_no_rows_and_reports_why(tmp_path, monkeypatch, capsys):
    code, upserts, _harness_dir, ws = _launch(
        tmp_path, monkeypatch, "store", [INTAKE], lambda *_a, **_k: (0, {"phases": [], "tasks": []}),
    )

    assert (code, upserts) == (1, [])
    assert "routing: decompose produced no tasks" in capsys.readouterr().out
    assert not (ws / "work").exists()


def test_store_mode_with_no_readable_result_returns_1_and_writes_no_rows(tmp_path, monkeypatch, capsys):
    code, upserts, _harness_dir, _ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], lambda *_a, **_k: (0, None))

    assert (code, upserts) == (1, [])
    assert "routing: decompose wrote no readable result at" in capsys.readouterr().out


def test_store_mode_with_a_failed_run_and_a_valid_result_writes_no_rows(tmp_path, monkeypatch, capsys):
    code, upserts, _harness_dir, _ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], lambda *_a, **_k: (3, RESULT))

    assert (code, upserts) == (1, [])
    assert "routing: decompose exited 3; no rows written" in capsys.readouterr().out


def test_edge_returns_the_result_json_and_none_for_missing_invalid_or_non_object(tmp_path):
    result = tmp_path / "result.json"
    script = "import sys, pathlib; c = sys.argv[2]; c and pathlib.Path(sys.argv[1]).write_text(c); sys.exit(int(sys.argv[3]))"
    pid = tmp_path / "x.pid"

    def run(content, code=0):
        return cli._run_decompose_for_result(
            [sys.executable, "-c", script, str(result), content, str(code)], {}, tmp_path / "x.log", result, pid,
        )

    result.write_text(json.dumps({"stale": True}))
    assert run("") == (0, None)  # a stale file from an earlier run is not read back
    assert run("{not json") == (0, None)
    assert run("[1]") == (0, None)
    assert run(json.dumps(RESULT)) == (0, RESULT)
    assert run(json.dumps(RESULT), 3) == (3, RESULT)
    assert not pid.exists()


def test_files_mode_launches_detached_and_calls_neither_edge_nor_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(route, "decompose_into_rows", _must_not_run)

    code, upserts, harness_dir, ws = _launch(tmp_path, monkeypatch, "files", [INTAKE], _must_not_run)

    assert code == 0 and upserts == []
    assert _wait_for(ws / "runs" / "fix-thing-1.pid")
    assert _wait_for(harness_dir / "recorded_argv.json")
    assert "--result-out" not in json.loads((harness_dir / "recorded_argv.json").read_text())
    assert (ws / "work" / "fix-thing" / "initiative.md").exists()


def test_store_mode_with_no_intake_row_falls_through_to_the_detached_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(route, "decompose_into_rows", _must_not_run)

    code, upserts, harness_dir, ws = _launch(tmp_path, monkeypatch, "store", [], _must_not_run)

    assert code == 0 and upserts == []
    assert _wait_for(ws / "runs" / "fix-thing-1.pid")
    assert _wait_for(harness_dir / "recorded_argv.json")


def test_store_mode_dry_run_runs_nothing_and_writes_no_rows(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(route, "decompose_into_rows", _must_not_run)

    code, upserts, _harness_dir, ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], _must_not_run, dry_run=True)

    assert (code, upserts) == (0, [])
    assert "dry-run: " in capsys.readouterr().out
    assert not (ws / "runs" / "fix-thing-1.pid").exists()


# A decompose launched over ssh stands in the login directory. Its process cwd is the work root, set where the
# process starts, so nothing in the run resolves a store-relative path against the home directory.


def test_a_detached_decompose_starts_in_the_work_root(tmp_path, monkeypatch):
    started = []

    class _Proc:
        pid = 4242

        def poll(self):
            return None

    monkeypatch.setattr(cli.subprocess, "Popen", lambda argv, **kwargs: started.append(kwargs) or _Proc())
    monkeypatch.setattr(cli, "_wait_for_exit", lambda *_a, **_k: None)
    monkeypatch.chdir(tmp_path)

    code, _upserts, _harness_dir, ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], _must_not_run, extra=("--detach",))

    assert code == 0
    assert started[0]["cwd"] == ws


def test_a_decompose_run_to_completion_starts_in_the_work_root(tmp_path, monkeypatch):
    seen = []

    def edge(argv, env, log_path, result_path, pid_path, *, cwd=None):
        seen.append(cwd)
        return 0, RESULT

    monkeypatch.chdir(tmp_path)
    code, _upserts, _harness_dir, ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], edge)

    assert code == 0
    assert seen == [ws]


def test_a_files_mode_decompose_starts_its_harness_in_the_work_root(tmp_path, monkeypatch):
    started = []
    real_popen = cli.subprocess.Popen

    def recording_popen(argv, **kwargs):
        started.append(kwargs.get("cwd"))
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(cli.subprocess, "Popen", recording_popen)
    monkeypatch.chdir(tmp_path)

    code, _upserts, harness_dir, ws = _launch(tmp_path, monkeypatch, "files", [INTAKE], _must_not_run)

    assert code == 0
    assert _wait_for(harness_dir / "recorded_argv.json")
    assert started == [ws]


def test_the_edge_runs_the_harness_in_the_directory_it_is_given(tmp_path):
    where = tmp_path / "workspace"
    where.mkdir()
    result = tmp_path / "result.json"
    script = "import os, json, sys, pathlib; pathlib.Path(sys.argv[1]).write_text(json.dumps({'cwd': os.getcwd()}))"

    code, got = cli._run_decompose_for_result(
        [sys.executable, "-c", script, str(result)], {}, tmp_path / "x.log", result, tmp_path / "x.pid", cwd=where,
    )

    assert (code, got) == (0, {"cwd": str(where)})


@pytest.mark.parametrize(("stub_model", "stamped"), [("phase", "phase"), ("task", None), (None, None)])
def test_a_hosted_run_stamps_the_lane_model_the_chairs_stub_carries_over_the_hosts_own(
    tmp_path, monkeypatch, stub_model, stamped,
):
    # The host's run of a decompose the chair placed on it (2026-11-21): the chair wrote `work/<id>/initiative.md` under
    # its own cartridge and copied it along with the intake. The host's cartridge names no lane model (`task`), so the
    # initiative row carries `phase` only through the stub.
    if stub_model is not None:
        stub = tmp_path / "workspace" / "work" / "fix-thing" / "initiative.md"
        stub.parent.mkdir(parents=True)
        stub.write_text(route.initiative_text("fix-thing", "Fix thing", REPO, "intake/fix-thing.md", "Body\n", stub_model))

    code, upserts, _harness_dir, _ws = _launch(tmp_path, monkeypatch, "store", [INTAKE], lambda *_a, **_k: (0, RESULT))

    assert code == 0
    head = next(r for r in upserts if r["kind"] == "initiative")
    assert head["extra"].get("lane_model") == stamped
    assert all("lane_model" not in r["extra"] for r in upserts if r["kind"] != "initiative")


def test_a_claimed_row_of_an_all_dropped_phase_finishes_approved_with_the_all_dropped_reason(tmp_path, capsys):
    from agent_tools import cli_route_launch, phase_all_dropped, worker_ports
    from harness import store_phases

    change = {"op": "insert", "initiative": "ship", "phase": "revise-1", "kind": "build", "repo": "", "requires": [],
              "band": 1, "seq": 0}
    store = worker_ports.Store(tmp_path)
    try:
        store.call(lambda c: store_phases.apply_changes(c, [change], "chair-loop"))
        claim = store.call(lambda c: store_phases.claim_next(c, "w1", [], 1))
        assert cli_route_launch._settle_all_dropped(tmp_path, "ship", "revise-1", "w1", claim.epoch) == 0
        row = store.call(lambda c: store_phases.get_row(c, "ship", "revise-1"))
    finally:
        store.close()
    assert (row["state"], row["outcome"], row["reason"]) == ("finished", "approved", phase_all_dropped.REASON)
    assert "was dropped" in capsys.readouterr().out
