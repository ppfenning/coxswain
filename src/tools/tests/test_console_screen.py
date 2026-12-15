import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from agent_tools import console_screen, runs_top
from agent_tools.draft_list import DraftRow
from agent_tools.run_store import Lane

_BEAT = "2026-09-28T12:50:33+00:00"
_NOW = datetime(2026, 9, 28, 12, 52, 33, tzinfo=UTC)
_EASTERN = ZoneInfo("America/New_York")


def _sections():
    return {
        "drafts": [DraftRow(id="foo", proposed_by="operator", age_seconds=3600)],
        "hosts": [{"name": "host-a", "state": "up", "capacity": 3, "in_use": 2, "beat_at": _BEAT, "versions_json": "{}"}],
        "lanes": [console_screen.LaneRow(run="run-1", host="host-a", heartbeat_at=_BEAT, phase="build", node="claude",
                                         attempt=2, turns=14, cost_usd=1.5, phases_landed=1, phases_total=2)],
        "chair": [{"holder": "sess-1", "state": "live", "minutes_ago": 2}],
        "spend": {"five_hour": 0.4, "weekly": 0.12, "hard_stop": 0.93},
        "needs_chair": [{"kind": "needs_chair", "ts": _BEAT}],
    }


def test_render_marks_selected_draft():
    assert console_screen.render(_sections(), selected=0, width=100, now=_NOW, tz=_EASTERN) == [
        "spend: 5h 40%  weekly 12%/93%",
        "drafts:",
        "> foo  operator  1h",
        "hosts:",
        "  host-a  2/3  up  beat=8:50 AM  2m ago  login ?",
        "lanes:",
        "  run-1  host-a  beat=8:50 AM  2m ago  build  claude  att 2  turns 14  $1.50  1/2 phases",
        "chair:",
        "  sess-1  (live, beat 2m ago)",
        "needs chair:",
        "  ?  ?  8:50 AM  2m ago",
    ]


def test_render_shows_spend_as_not_available_when_a_ceiling_is_missing():
    sections = {**_sections(), "spend": {"five_hour": None, "weekly": None, "hard_stop": 0.93}}
    lines = console_screen.render(sections, selected=-1, width=80, now=_NOW, tz=_EASTERN)
    assert lines[0] == "spend: 5h n/a  weekly n/a"


def test_render_omits_the_spend_line_when_no_spend_section_is_given():
    sections = {k: v for k, v in _sections().items() if k != "spend"}
    lines = console_screen.render(sections, selected=-1, width=80, now=_NOW, tz=_EASTERN)
    assert lines[0] == "drafts:"


def test_with_local_host_appends_a_synthetic_row_when_absent():
    hosts = [{"name": "host-a", "capacity": 2, "state": "up"}]
    assert console_screen.with_local_host(hosts, "host-b", 3) == [
        {"name": "host-a", "capacity": 2, "state": "up"},
        {"name": "host-b", "capacity": 3, "state": "active"},
    ]


def test_with_local_host_gives_the_local_row_the_local_capacity_not_the_table_capacity():
    hosts = [{"name": "host-b", "capacity": 10, "state": "up"}]
    assert console_screen.with_local_host(hosts, "host-b", 4) == [{"name": "host-b", "capacity": 4, "state": "up"}]


def test_with_local_host_keeps_another_hosts_table_capacity():
    hosts = [{"name": "host-a", "capacity": 2, "state": "up"}, {"name": "host-b", "capacity": 10, "state": "up"}]
    assert console_screen.with_local_host(hosts, "host-b", 4) == [
        {"name": "host-a", "capacity": 2, "state": "up"},
        {"name": "host-b", "capacity": 4, "state": "up"},
    ]


def test_with_local_host_does_not_mutate_its_input_rows():
    hosts = [{"name": "host-a", "capacity": 2, "state": "up"}, {"name": "host-b", "capacity": 10, "state": "up"}]
    before = [dict(row) for row in hosts]
    local_row = hosts[1]
    result = console_screen.with_local_host(hosts, "host-b", 4)
    assert hosts == before
    assert local_row == {"name": "host-b", "capacity": 10, "state": "up"}
    assert result[1] is not local_row


def test_render_formats_timestamps_as_local_clock_time_plus_age_not_the_raw_iso_string():
    lines = console_screen.render(_sections(), selected=-1, width=80, now=_NOW, tz=_EASTERN)
    host_line = next(line for line in lines if line.startswith("  host-a"))
    assert "8:50 AM" in host_line
    assert "2m ago" in host_line
    assert _BEAT not in host_line


def test_host_beat_falls_back_to_never_when_absent():
    sections = {**_sections(), "hosts": [{"name": "host-a", "state": "up", "capacity": 2, "beat_at": None, "versions_json": "{}"}]}
    lines = console_screen.render(sections, selected=-1, width=80, now=_NOW, tz=_EASTERN)
    assert "beat=never" in next(line for line in lines if line.startswith("  host-a"))


def test_clock_and_age_formats_a_literal_timestamp():
    assert console_screen._clock_and_age(_BEAT, _NOW, _EASTERN) == "8:50 AM  2m ago"


def test_clock_and_age_returns_placeholder_for_unparseable_timestamp():
    assert console_screen._clock_and_age("not-a-timestamp", _NOW, _EASTERN) == "?"


def _actions_store(runs_dir: Path, rows: list[dict]) -> None:
    """A real sqlite store at `runs_dir`/cox.db holding `rows` as chair_actions rows (ts, kind, target, an empty action_json)."""
    runs_dir.mkdir(parents=True)
    conn = sqlite3.connect(runs_dir / "cox.db")
    with conn:
        conn.execute("CREATE TABLE chair_actions (ts TEXT, kind TEXT, target TEXT, action_json TEXT)")
        conn.executemany("INSERT INTO chair_actions VALUES (?, ?, ?, '{}')", [(r["ts"], r.get("kind"), r.get("target")) for r in rows])
    conn.close()


def test_gather_keeps_only_recent_needs_chair(monkeypatch, tmp_path):
    now = "2026-09-28T12:00:00+00:00"
    recent = {"kind": "needs_chair", "ts": "2026-09-28T11:55:00+00:00", "target": None, "action_json": "{}"}
    stale = {"kind": "needs_chair", "ts": "2026-09-28T00:00:00+00:00", "target": None, "action_json": "{}"}
    keyless = {"ts": "2026-09-28T11:59:00+00:00", "kind": None, "target": None, "action_json": "{}"}
    runs_dir = tmp_path / "runs"
    _actions_store(runs_dir, [recent, stale, keyless])
    host_row = {"name": "host-a", "state": "up", "capacity": 2}
    lane_row = Lane("run-1", "host-a", "2026-09-28T00:00:00+00:00", _BEAT)
    chair_row = {"holder": "sess-1", "state": "live", "minutes_ago": 0}
    spend = {"five_hour": None, "weekly": None, "hard_stop": 0.93}

    monkeypatch.setattr(console_screen.draft_list, "read_drafts", lambda work_dir, now: ["draft-row"])
    monkeypatch.setattr(console_screen.run_store, "hosts", lambda runs_dir: [host_row])
    monkeypatch.setattr(console_screen.run_store, "live_lanes", lambda runs_dir, now: [lane_row])
    monkeypatch.setattr(console_screen.runs_top_screen, "chair_now", lambda runs_dir: chair_row)
    monkeypatch.setattr(console_screen.runs_top_screen, "rows_now", lambda runs_dir: [])
    monkeypatch.setattr(console_screen.run_store, "work_items", lambda runs_dir: [])

    result = console_screen.gather(runs_dir, Path("/work"), now, "host-b", 3, spend)

    assert result == {
        "drafts": ["draft-row"],
        "hosts": [{**host_row, "in_use": 1}, {"name": "host-b", "capacity": 3, "state": "active", "in_use": 0}],
        "lanes": [console_screen.LaneRow(run="run-1", host="host-a", heartbeat_at=_BEAT, phase="", node="",
                                          attempt=0, turns=0, cost_usd=0.0, phases_landed=0, phases_total=0)],
        "chair": [chair_row],
        "spend": spend,
        "needs_chair": [recent],
    }


def test_gather_reads_no_needs_chair_row_older_than_the_actions_window(monkeypatch, tmp_path):
    """The console's read takes the chair actions window: a row older than it is not read at all."""
    now = "2026-09-28T12:00:00+00:00"
    runs_dir = tmp_path / "runs"
    _actions_store(runs_dir, [
        {"kind": "needs_chair", "ts": "2026-09-01T11:59:00+00:00", "target": "old"},
        {"kind": "needs_chair", "ts": "2026-09-28T11:58:00+00:00", "target": "new"},
    ])
    actions = console_screen.chair_read_stale.read_chair_actions(runs_dir, console_screen._parse_iso(now))
    assert [r["target"] for r in actions] == ["new"]


def test_needs_chair_rows_collapse_to_the_newest_per_initiative_and_cause():
    older = {"kind": "needs_chair", "ts": "2026-09-28T07:09:36Z", "target": "i", "action_json": {"initiative": "i", "cause": "stranded"}}
    newer = {"kind": "needs_chair", "ts": "2026-09-28T07:18:55Z", "target": "i", "action_json": '{"initiative": "i", "cause": "stranded"}'}
    assert console_screen.newest_per_item([older, newer]) == [newer]


def test_gather_reads_drafts_from_the_workspace_work_directory(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(console_screen.draft_list, "read_drafts", lambda work_dir, now: seen.append(work_dir) or [])
    monkeypatch.setattr(console_screen.run_store, "hosts", lambda runs_dir: [])
    monkeypatch.setattr(console_screen.run_store, "live_lanes", lambda runs_dir, now: [])
    monkeypatch.setattr(console_screen.runs_top_screen, "chair_now", lambda runs_dir: None)
    monkeypatch.setattr(console_screen.runs_top_screen, "rows_now", lambda runs_dir: [])
    spend = {"five_hour": None, "weekly": None, "hard_stop": 0.93}
    console_screen.gather(tmp_path / "runs", tmp_path, "2026-09-28T12:00:00+00:00", "host-b", 3, spend)
    assert seen == [tmp_path / "work"]


def test_lane_line_shows_its_own_runs_top_phase_and_its_initiatives_phase_progress():
    """The PHASE is the run's own `rows_now` row, never a value inferred from row order; progress is a count
    of phases whose items are all `done` or `dropped`."""
    lane = Lane("acme-3", "host-a", "2026-09-28T00:00:00+00:00", _BEAT)
    run_rows = {"acme-3": runs_top.Row(run="acme-3", alive=True, phase="build", node="claude", attempt=2,
                                        turns=14, cost_usd=1.5, verdict="", status="running")}
    items = [
        {"initiative": "acme", "phase": "plan", "state": "done"},
        {"initiative": "acme", "phase": "plan", "state": "dropped"},
        {"initiative": "acme", "phase": "build", "state": "open"},
    ]

    rows = console_screen._lane_rows([lane], run_rows, items)
    line = console_screen._lane_line(rows[0], _NOW, _EASTERN)

    assert "build" in line
    assert "1/2 phases" in line


def test_lane_line_shows_the_runs_short_id_and_the_run_key_when_it_has_none():
    lane = Lane("acme-20261005-long-slug", "host-a", "2026-09-28T00:00:00+00:00", _BEAT)
    with_id = runs_top.Row(run=lane.run, alive=True, phase="build", node="claude", attempt=1, turns=1, cost_usd=0.0,
                           verdict="", status="running", short_id="I7-2")
    without = runs_top.Row(run=lane.run, alive=True, phase="build", node="claude", attempt=1, turns=1, cost_usd=0.0,
                           verdict="", status="running")

    short = console_screen._lane_line(console_screen._lane_rows([lane], {lane.run: with_id}, [])[0], _NOW, _EASTERN)
    keyed = console_screen._lane_line(console_screen._lane_rows([lane], {lane.run: without}, [])[0], _NOW, _EASTERN)

    assert short.startswith("I7-2  ")
    assert lane.run not in short
    assert keyed.startswith(lane.run)


def test_gather_reads_work_items_once_per_snapshot_window(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(console_screen.draft_list, "read_drafts", lambda work_dir, now: [])
    monkeypatch.setattr(console_screen.run_store, "hosts", lambda runs_dir: [])
    monkeypatch.setattr(console_screen.run_store, "live_lanes", lambda runs_dir, now: [])
    monkeypatch.setattr(console_screen.runs_top_screen, "chair_now", lambda runs_dir: None)
    monkeypatch.setattr(console_screen.runs_top_screen, "rows_now", lambda runs_dir: [])
    monkeypatch.setattr(console_screen.run_store, "work_items", lambda runs_dir: calls.append(runs_dir) or [])
    spend = {"five_hour": None, "weekly": None, "hard_stop": 0.93}
    runs_dir = tmp_path / "runs"

    console_screen.gather(runs_dir, tmp_path, "2026-09-28T12:00:00+00:00", "host-b", 3, spend)
    console_screen.gather(runs_dir, tmp_path, "2026-09-28T12:00:00+00:00", "host-b", 3, spend)

    assert len(calls) == 1
