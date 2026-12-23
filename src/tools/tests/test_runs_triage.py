import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_tools import run_store
from agent_tools.chair_read_stale import read_chair_actions
from agent_tools.runs_triage import (
    Attempt,
    GitMainReader,
    StoreTriageReader,
    SurfaceStatus,
    TriageError,
    main_lookup_argv,
    pick_newest_run,
    record_facts,
    refusal_row,
    render_json,
    render_text,
    run,
    surface_status,
    tail_lines,
    triage_task,
)
from tests.chair_actions_store import chair_actions_store

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
OLD = (NOW - timedelta(days=30)).isoformat()
RECENT = (NOW - timedelta(hours=1)).isoformat()


OUTPUT_25 = "\n".join(f"out {i}" for i in range(1, 26))

FULL_RECORD = {
    "initiative": "init-a",
    "phase": "p1",
    "state": "quarantined",
    "surfaces": ["agent_tools/a.py", "agent_tools/b.py", "agent_tools/c.py (new)"],
    "review": {"verdict": "revise", "objection": "no test for the empty row"},
    "failed_check": {"command": "pytest -q", "output": OUTPUT_25},
}

ATTEMPTS = [
    {"seq": 2, "kind": "build", "cause": "review_revise", "reason": "adversary objected"},
    {"seq": 1, "kind": "build", "cause": "check_failed", "reason": "pytest failed"},
]

REFUSAL = {"time": "2026-10-16T10:00:00Z", "head": "abc123", "reason": "main moved"}


class StubStore:
    def __init__(self, records, attempts=(), run_id=None, refusals=None):
        self.records = records
        self._attempts = attempts
        self.run_id = run_id
        self.refusals = refusals or {}

    def task_record(self, task_id):
        return self.records.get(task_id)

    def attempts(self, task_id):
        return list(self._attempts)

    def newest_run_id(self, task_id):
        return self.run_id

    def land_refusal(self, phase):
        return self.refusals.get(phase)


class StubGit:
    def __init__(self, on_main):
        self.on_main = set(on_main)

    def path_exists_on_main(self, path):
        return path in self.on_main


def full_triage():
    store = StubStore({"t-7": FULL_RECORD}, ATTEMPTS, "run-9", {"p1": REFUSAL})
    return triage_task("t-7", store, StubGit({"agent_tools/a.py"}))


def test_full_text():
    assert render_text(full_triage()) == (
        "task t-7  initiative=init-a  phase=p1  state=quarantined  newest_run=run-9\n"
        "attempts:\n"
        "  1 build cause=check_failed reason=pytest failed\n"
        "  2 build cause=review_revise reason=adversary objected\n"
        "review: revise\n"
        "  objection: no test for the empty row\n"
        "failed check: pytest -q\n"
        "  out 6\n  out 7\n  out 8\n  out 9\n  out 10\n  out 11\n  out 12\n  out 13\n"
        "  out 14\n  out 15\n  out 16\n  out 17\n  out 18\n  out 19\n  out 20\n  out 21\n"
        "  out 22\n  out 23\n  out 24\n  out 25\n"
        "land refusal: time=2026-10-16T10:00:00Z head=abc123\n"
        "  reason: main moved\n"
        "surfaces:\n"
        "  present agent_tools/a.py\n"
        "  missing agent_tools/b.py\n"
        "  new agent_tools/c.py"
    )


def test_full_json():
    assert render_json(full_triage()) == (
        '{"task_id": "t-7", "initiative": "init-a", "phase": "p1", "state": "quarantined", '
        '"newest_run_id": "run-9", "attempts": ['
        '{"seq": 1, "kind": "build", "cause": "check_failed", "reason": "pytest failed"}, '
        '{"seq": 2, "kind": "build", "cause": "review_revise", "reason": "adversary objected"}], '
        '"review": {"verdict": "revise", "objection": "no test for the empty row", "findings": []}, '
        '"failed_check": {"command": "pytest -q", "output_tail": '
        '"out 6\\nout 7\\nout 8\\nout 9\\nout 10\\nout 11\\nout 12\\nout 13\\nout 14\\nout 15\\n'
        'out 16\\nout 17\\nout 18\\nout 19\\nout 20\\nout 21\\nout 22\\nout 23\\nout 24\\nout 25"}, '
        '"land_refusal": {"time": "2026-10-16T10:00:00Z", "head": "abc123", "reason": "main moved"}, '
        '"surfaces": [{"path": "agent_tools/a.py", "status": "present"}, '
        '{"path": "agent_tools/b.py", "status": "missing"}, '
        '{"path": "agent_tools/c.py", "status": "new"}], "checkpoint_reason": null}'
    )


def test_unknown_task_is_a_value():
    result = triage_task("nope", StubStore({}), StubGit(()))
    assert result == TriageError("nope", "unknown task id: nope")


def empty_triage():
    record = {"initiative": "init-b", "phase": "p2", "state": "planned", "surfaces": []}
    return triage_task("t-1", StubStore({"t-1": record}), StubGit(()))


def test_empty_blocks_text():
    assert render_text(empty_triage()) == (
        "task t-1  initiative=init-b  phase=p2  state=planned  newest_run=-\n"
        "attempts: none recorded\n"
        "review: none recorded\n"
        "failed check: none recorded\n"
        "land refusal: none recorded\n"
        "surfaces: none listed"
    )


def test_empty_blocks_json():
    assert render_json(empty_triage()) == (
        '{"task_id": "t-1", "initiative": "init-b", "phase": "p2", "state": "planned", '
        '"newest_run_id": null, "attempts": [], "review": null, "failed_check": null, '
        '"land_refusal": null, "surfaces": [], "checkpoint_reason": null}'
    )


def triage_of(**facts):
    record = {"initiative": "init-b", "phase": "p2", "state": "planned", "surfaces": [], **facts}
    return triage_task("t-1", StubStore({"t-1": record}), StubGit(()))


def revise(objection, findings):
    return {"review": {"verdict": "revise", "objection": objection}, "review_findings": findings}


REVIEW_TAIL = "failed check: none recorded\nland refusal: none recorded\nsurfaces: none listed"


def test_findings_print_under_review_when_objection_is_empty():
    text = render_text(triage_of(**revise("", ["first problem", "second\nproblem  here"])))
    assert text.split("\n")[2:] == [
        "review: revise",
        "  first problem",
        "  second problem here",
        *REVIEW_TAIL.split("\n"),
    ]


def test_findings_are_capped_at_five_with_a_remainder_line():
    findings = [f"finding {i}" for i in range(1, 8)]
    lines = render_text(triage_of(**revise("", findings))).split("\n")
    assert lines[3:9] == [f"  finding {i}" for i in range(1, 6)] + ["  ... and 2 more"]
    assert "  finding 6" not in lines
    assert json.loads(render_json(triage_of(**revise("", findings))))["review"]["findings"] == findings


def test_exactly_five_findings_have_no_remainder_line():
    text = render_text(triage_of(**revise("", [f"f{i}" for i in range(5)])))
    assert "more" not in text


def test_empty_objection_without_findings_keeps_today_line():
    assert "review: revise\n  objection: \n" in render_text(triage_of(**revise("", [])))


def test_checkpoint_reason_prints_and_is_in_json():
    reason = "re-scope: partial work touches forge_github.py outside the task's surfaces"
    triage = triage_of(checkpoint_reason=reason)
    assert "review: none recorded\nfix loop stopped: " + reason + "\nfailed check:" in render_text(triage)
    assert json.loads(render_json(triage))["checkpoint_reason"] == reason
    with_review = render_text(triage_of(checkpoint_reason=reason, **revise("an objection", [])))
    assert f"  objection: an objection\nfix loop stopped: {reason}\n" in with_review


def test_nonempty_objection_hides_findings_and_matches_full_text():
    record = {**FULL_RECORD, "review_findings": ["hidden one", "hidden two"]}
    store = StubStore({"t-7": record}, ATTEMPTS, "run-9", {"p1": REFUSAL})
    triage = triage_task("t-7", store, StubGit({"agent_tools/a.py"}))
    assert render_text(triage) == render_text(full_triage())
    assert "hidden" not in render_text(triage)


def test_record_facts_maps_findings_and_checkpoint_reason():
    facts = record_facts(
        {
            "review": {
                "verdict": "revise",
                "findings": [
                    {"detail": "one"},
                    {"detail": ""},
                    {"detail": 3},
                    {"other": "x"},
                    "bare",
                    {"detail": "two"},
                ],
            },
            "fix_loop": {"checkpoint_reason": "re-scope: outside surfaces"},
        }
    )
    assert facts["review_findings"] == ["one", "two"]
    assert facts["checkpoint_reason"] == "re-scope: outside surfaces"
    assert facts["review"] == {"verdict": "revise", "objection": ""}


def test_record_facts_without_the_new_keys_yields_none_of_them():
    facts = record_facts({"review": {"verdict": "approve"}, "fix_loop": "stopped"})
    assert (facts["review_findings"], facts["checkpoint_reason"]) == ([], None)
    assert record_facts(None)["checkpoint_reason"] is None


def test_tail_keeps_last_twenty_lines():
    assert tail_lines(OUTPUT_25).splitlines() == [f"out {i}" for i in range(6, 26)]


def test_tail_keeps_short_output_whole():
    assert tail_lines("a\nb\nc") == "a\nb\nc"


def test_surface_status_rules():
    assert surface_status("x.py (new)", False) == SurfaceStatus("x.py", "new")
    assert surface_status("x.py (new)", True) == SurfaceStatus("x.py", "present")
    assert surface_status("x.py", True) == SurfaceStatus("x.py", "present")
    assert surface_status("x.py", False) == SurfaceStatus("x.py", "missing")


def test_run_text_and_json_use_the_stub_readers():
    store, git = StubStore({"t-7": FULL_RECORD}, ATTEMPTS, "run-9", {"p1": REFUSAL}), StubGit({"agent_tools/a.py"})
    assert run("t-7", False, store=store, git=git) == (0, render_text(full_triage()))
    code, out = run("t-7", True, store=store, git=git)
    assert (code, json.loads(out)["newest_run_id"]) == (0, "run-9")


def test_run_unknown_task_is_nonzero_with_one_line():
    code, out = run("nope", False, store=StubStore({}), git=StubGit([]))
    assert (code, out) == (1, "unknown task id: nope")


def test_newest_run_is_by_parsed_time_not_text():
    rows = [
        {"run_id": "run-x", "started_at": "2026-10-17T01:00:00Z", "launched_at": None},
        {"run_id": "run-y", "started_at": "2026-10-17T05:30:00+05:00", "launched_at": None},
    ]
    # run-y is 00:30 UTC but its text sorts after run-x (01:00 UTC): text order and time order disagree.
    assert max(rows, key=lambda r: r["started_at"])["run_id"] == "run-y"
    assert pick_newest_run(rows) == "run-x"
    assert pick_newest_run(list(reversed(rows))) == "run-x"
    later = {"run_id": "run-c", "started_at": None, "launched_at": "2026-10-17T02:00:00+00:00"}
    assert pick_newest_run([*rows, later]) == "run-c"
    assert pick_newest_run([]) is None


RUN_1 = {"review": {"verdict": "approve"}}
RUN_2 = {
    "review": {"verdict": "revise"},
    "arbitration": {"reasoning": "No test for the empty row."},
    "build": {
        "commands_run": [
            {"command": "ruff check", "output": "ok", "exit_code": 0},
            {"command": "pytest -q", "output": "1 failed", "exit_code": 1},
            {"command": "git status", "output": "clean", "source": "trace"},
        ]
    },
}


@pytest.fixture
def sqlite_store(monkeypatch, tmp_path):
    path = tmp_path / "cox.db"
    seed = sqlite3.connect(path)
    seed.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, launched_at TEXT, started_at TEXT)")
    seed.execute("CREATE TABLE task_records (run_id TEXT, phase_id TEXT, task_id TEXT, record_json TEXT)")
    seed.execute(
        "CREATE TABLE attempts (run_id TEXT, task_id TEXT, phase_id TEXT, seq INTEGER, kind TEXT, reason TEXT)"
    )
    seed.executemany(
        "INSERT INTO runs VALUES (?, ?, ?)",
        [
            ("run-1", "2026-10-17T00:50:00Z", "2026-10-17T05:30:00+05:00"),
            ("run-2", "2026-10-17T01:10:00+00:00", "2026-10-17T01:30:00+00:00"),
            ("run-3", None, "2026-10-18T00:00:00Z"),
        ],
    )
    seed.executemany(
        "INSERT INTO task_records VALUES (?, ?, ?, ?)",
        [
            ("run-1", "p1", "t-7", json.dumps(RUN_1)),
            ("run-2", "p1", "t-7", json.dumps(RUN_2)),
            ("run-3", "p1", "t-8", "{}"),
        ],
    )
    seed.executemany(
        "INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("run-1", "t-7", "p1", 1, "build", "first"),
            ("run-2", "t-7", "p1", 2, "build", "second"),
            ("run-3", "t-8", "p1", 1, "build", "other task"),
        ],
    )
    seed.commit()
    seed.close()

    def opened(_runs_dir):
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn, "?"

    monkeypatch.setattr(run_store, "open_store", opened)
    return tmp_path


def sqlite_reader(runs_dir):
    item = {"task_id": "t-7", "initiative": "init-a", "phase": "p1", "state": "quarantined", "surfaces": '["a.py"]'}
    return StoreTriageReader(runs_dir, NOW, queue_reader=lambda *_a: [item])


def test_store_reader_runs_its_sql_against_sqlite(sqlite_store):
    reader = sqlite_reader(sqlite_store)
    assert reader.newest_run_id("t-7") == "run-2"
    assert reader.newest_run_id("t-8") == "run-3"
    assert [a["reason"] for a in reader.attempts("t-7")] == ["first", "second"]
    record = reader.task_record("t-7")
    assert (record["initiative"], record["phase"], record["state"], record["surfaces"]) == (
        "init-a",
        "p1",
        "quarantined",
        ["a.py"],
    )
    assert record["review"] == {"verdict": "revise", "objection": "No test for the empty row."}
    assert record["failed_check"] == {"command": "pytest -q", "output": "1 failed"}
    assert reader.unreadable is False


def test_run_reads_a_sqlite_store_end_to_end(sqlite_store):
    chair_actions_store(sqlite_store, [land_store_row(RECENT, "init-a", "p1", "main moved")])
    code, out = run("t-7", True, store=sqlite_reader(sqlite_store), git=StubGit([]))
    doc = json.loads(out)
    assert (code, doc["newest_run_id"], doc["land_refusal"]["reason"]) == (0, "run-2", "main moved")
    assert doc["surfaces"] == [{"path": "a.py", "status": "missing"}]


def test_unreadable_store_is_named_in_the_unknown_task_message(monkeypatch, tmp_path):
    monkeypatch.setattr(run_store, "open_store", lambda _runs_dir: None)
    reader = StoreTriageReader(tmp_path, NOW, queue_reader=lambda *_a: [])
    code, out = run("t-7", False, store=reader, git=StubGit([]))
    assert code == 1 and "\n" not in out
    assert out.startswith("unknown task id: t-7") and "could not be read" in out


def test_land_refusal_needs_a_task_record_first():
    reader = StoreTriageReader(Path("."), NOW, queue_reader=lambda *_a: [])
    assert reader.land_refusal("p1") is None


def land_row(ts, initiative, phase, status, reason=""):
    doc = {"kind": "land_phase", "initiative": initiative, "phase": phase, "run": "r1", "status": status, "head": "h1"}
    return {"ts": ts, "kind": "land_phase", "target": initiative, "action_json": json.dumps({**doc, "reason": reason})}


def test_refusal_row_keeps_the_initiative_and_phase():
    rows = [
        land_row("2026-10-16T10:00:00Z", "init-a", "p1", "refused", "main moved"),
        land_row("2026-10-16T11:00:00Z", "init-a", "p2", "refused", "other phase"),
        land_row("2026-10-16T12:00:00Z", "init-b", "p1", "refused", "other initiative"),
    ]
    assert refusal_row(rows, "init-a", "p1") == {"time": "2026-10-16T10:00:00Z", "head": "h1", "reason": "main moved"}
    assert refusal_row(rows, "init-a", "p9") is None


def land_store_row(ts, initiative, phase, reason):
    """A refused land_phase row for `chair_actions_store`: its run, head and reason go into the action_json."""
    return {"ts": ts, "kind": "land_phase", "target": initiative, "status": "refused",
            "initiative": initiative, "phase": phase, "run": "r1", "head": "h1", "reason": reason}


def _queued_reader(runs_dir):
    item = {"kind": "task", "task_id": "t-7", "initiative": "init-a", "phase": "p1", "state": "quarantined",
            "surfaces": ["a.py"]}
    reader = StoreTriageReader(runs_dir, NOW, queue_reader=lambda *_a: [item])
    assert reader.task_record("t-7")["surfaces"] == ["a.py"]
    return reader


def test_store_reader_land_refusal_reads_the_latest_refusal_from_a_real_store(tmp_path):
    runs_dir = chair_actions_store(tmp_path / "runs", [
        land_store_row(OLD, "init-a", "p1", "refused long ago"),
        land_store_row(RECENT, "init-a", "p1", "main moved"),
    ])
    assert _queued_reader(runs_dir).land_refusal("p1")["reason"] == "main moved"


def test_store_reader_land_refusal_leaves_out_a_refusal_older_than_the_chair_actions_window(tmp_path):
    runs_dir = chair_actions_store(tmp_path / "runs", [land_store_row(OLD, "init-a", "p1", "refused long ago")])
    assert _queued_reader(runs_dir).land_refusal("p1") is None
    assert refusal_row(read_chair_actions(runs_dir), "init-a", "p1")["reason"] == "refused long ago"


def test_store_reader_land_refusal_with_no_chair_actions_table_leaves_the_store_readable(sqlite_store):
    reader = sqlite_reader(sqlite_store)
    assert reader.task_record("t-7") is not None
    assert reader.land_refusal("p1") is None
    assert reader.unreadable is False


def test_store_reader_land_refusal_is_gone_once_a_later_land_landed(tmp_path):
    """The query does not filter on status, so a landed row after the refusal still supersedes it."""
    landed = {**land_store_row(RECENT, "init-a", "p1", ""), "status": "landed"}
    runs_dir = chair_actions_store(tmp_path / "runs", [land_store_row(OLD, "init-a", "p1", "refused long ago"), landed])
    assert _queued_reader(runs_dir).land_refusal("p1") is None


def test_git_reader_builds_a_read_only_main_lookup():
    calls = []

    def runner(argv, **_kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0 if argv[3] != "rev-parse" or argv[-1].startswith("main") else 1)

    assert GitMainReader("/repo", runner).path_exists_on_main("agent_tools/a.py") is True
    assert calls[-1] == main_lookup_argv("/repo", "main", "agent_tools/a.py")
    assert calls[-1][3:5] == ["cat-file", "-e"] and calls[-1][-1] == "main:agent_tools/a.py"
    assert not {"checkout", "switch", "restore", "worktree"} & {a for c in calls for a in c}
    assert GitMainReader("/repo", lambda argv, **_kw: SimpleNamespace(returncode=1)).path_exists_on_main("x") is False


def test_attempts_sorted_by_seq():
    assert full_triage().attempts == (
        Attempt(1, "build", "check_failed", "pytest failed"),
        Attempt(2, "build", "review_revise", "adversary objected"),
    )
