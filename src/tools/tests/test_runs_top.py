from agent_tools.events import Event
from agent_tools.runs_top import (
    STALL_S,
    Row,
    _chair_line,
    _status,
    column_widths,
    remote_row,
    render,
    row,
    tail_lines,
)


def _chair(state: str) -> dict:
    return {"holder": "loop-a", "state": state, "minutes_ago": 12}


def test_a_stale_chair_line_says_no_chair_is_running_and_names_the_start_command():
    assert _chair_line(_chair("stale")) == "chair: loop-a (stale, beat 12m ago); no chair is running: `cox chair run`"


def test_a_crashed_chair_line_says_no_chair_is_running_and_names_the_start_command():
    assert _chair_line(_chair("crashed")) == "chair: loop-a (crashed, beat 12m ago); no chair is running: `cox chair run`"


def test_a_live_chair_line_and_no_chair_file_keep_their_lines():
    assert _chair_line(_chair("live")) == "chair: loop-a (live, beat 12m ago)"
    assert _chair_line(None) == "chair: none"


def test_a_dead_chair_line_keeps_the_start_command_whole_at_80_columns():
    for state in ("stale", "crashed"):
        assert "`cox chair run`" in render([], 80, _chair(state))[0]


def test_a_dead_chair_line_with_a_long_holder_gives_up_the_head_not_the_command():
    long = {"holder": "chair-2026-11-07-session-0123456789abcdef", "state": "crashed", "minutes_ago": 1440}
    assert render([], 80, long)[0] == "chair: chair-2026-11-07-session-012345678…; no chair is running: `cox chair run`"


def test_a_live_chair_line_is_cut_plainly_at_the_width():
    assert render([], 20, _chair("live"))[0] == "chair: loop-a (live,"


def test_the_last_node_started_and_verdict_win():
    events = [
        Event("r1", "node_started", 0, {"node": "build", "attempt": 1}),
        Event("r1", "node_started", 1, {"node": "review", "attempt": 1}),
        Event("r1", "verdict", 2, {"node": "review", "verdict": "revise"}),
    ]
    r = row("r1", True, ["build"], events, [])
    assert r.node == "review"
    assert r.attempt == 1
    assert r.verdict == "revise"


def test_a_quarantined_event_gives_status_quarantined():
    events = [Event("r1", "task_quarantined", 0, {"task": "t1", "reason": "boom"})]
    r = row("r1", True, ["build"], events, [])
    assert r.status == "quarantined"


def test_a_dead_run_with_no_events_is_exited():
    r = row("r1", False, [], [], [])
    assert r.status == "exited"


def test_turns_sum_across_calls():
    calls = [{"node": "build", "attempt": 1, "turns": 3, "cost_usd": 0.5}, {"node": "build", "attempt": 2, "turns": 2, "cost_usd": 0.25}]
    r = row("r1", True, [], [], calls)
    assert r.turns == 5


def test_cost_sums_across_calls():
    calls = [{"node": "build", "attempt": 1, "turns": 3, "cost_usd": 0.5}, {"node": "build", "attempt": 2, "turns": 2, "cost_usd": 0.25}]
    assert row("r1", True, [], [], calls).cost_usd == 0.75


def test_render_cuts_every_line_and_sorts_alive_first():
    rows = [
        Row("zzz", False, "build", "review", 1, 5, 1234, "revise", "exited"),
        Row("aaa", True, "build", "build", 2, 3, 500, "", "running"),
    ]
    lines = render(rows, 12)
    assert all(len(line) <= 12 for line in lines)
    assert "aaa" in lines[1]
    assert "zzz" in lines[2]


def test_render_of_no_rows_prints_the_no_runs_message():
    lines = render([], 40)
    assert lines[0].startswith("RUN")
    assert lines[1] == "all lanes clear"


def test_a_width_of_10_does_not_raise():
    rows = [Row("run-1", True, "build", "build", 1, 1, 1, "", "running")]
    lines = render(rows, 10)
    assert all(len(line) <= 10 for line in lines)


def test_a_row_with_a_short_id_shows_it_in_place_of_the_run_key():
    line = render([row("acme-20261005-long-slug", True, [], [], [], short_id="I7-2")], 200)[1]
    assert "I7-2" in line
    assert "acme-20261005-long-slug" not in line


def test_a_row_with_no_short_id_shows_the_run_key():
    assert "acme-20261005-long-slug" in render([row("acme-20261005-long-slug", True, [], [], [])], 200)[1]


def test_a_remote_row_carries_its_short_id():
    assert remote_row("acme-1", "host-a", 5, short_id="I7-2").short_id == "I7-2"


def test_row_with_a_ceiling_carries_the_applied_tier_and_effort():
    ceiling = {"requested": {"tier": "deep", "effort": None}, "applied": {"tier": "standard", "effort": "high"}, "profile": "p.yaml"}
    r = row("r1", True, [], [], [], ceiling)
    assert r.ceiling == "standard/high"


def test_row_with_no_ceiling_has_an_empty_ceiling_label():
    r = row("r1", True, [], [], [])
    assert r.ceiling == ""


def test_render_shows_ceil_column_for_a_row_that_carries_one():
    rows = [Row("run-1", True, "build", "build", 1, 1, 1, "", "running", "standard/high")]
    lines = render(rows, 80)
    assert "CEIL" in lines[0]
    assert "standard/high" in lines[1]


def test_a_60_character_host_is_capped_and_the_ceil_cell_stays_inside_120_columns():
    host = "h" * 60
    rows = [Row("run-1", True, "build", "build", 1, 1, 1, "", "running", "standard/high", host=host)]
    line = render(rows, 120)[1]
    assert "standard/high" in line
    assert len(line) <= 120
    assert "h" * 23 + "…" in line
    assert "h" * 24 not in line


def test_a_host_at_or_under_the_cap_renders_whole():
    at_cap = "a" * 24
    rows = [
        Row("run-1", True, "build", "build", 1, 1, 1, "", "running", "standard/high", host=at_cap),
        Row("run-2", True, "build", "build", 1, 1, 1, "", "running", "standard/high", host="host-a"),
    ]
    lines = render(rows, 120)
    assert at_cap in lines[1]
    assert "host-a" in lines[2]
    assert "…" not in "".join(lines)


def test_a_row_with_no_host_still_shows_the_question_mark():
    rows = [Row("run-1", True, "build", "build", 1, 1, 1, "", "running", "standard/high")]
    assert "?" in render(rows, 120)[1].split()


def test_column_widths_on_rows_of_unequal_width():
    rows = [
        Row("r1", True, "build", "review_charter", 1, 3, 500, "", "running"),
        Row("r2", True, "build", "b", 1, 3, 500, "", "running"),
    ]
    widths = column_widths(rows, ("RUN", "MACHINE", "PHASE", "NODE"))
    assert widths == (len("RUN"), len("MACHINE"), len("build"), len("review_charter"))


_HEADERS = ("RUN", "MACHINE", "PHASE", "NODE", "ATT", "TURNS", "TOKENS", "VERDICT", "STATUS", "CEIL", "BY")


def test_render_aligns_a_long_and_a_short_node_so_att_starts_at_the_same_index():
    long_row = Row("r1", True, "build", "review_charter", 1, 3, 500, "", "running")
    short_row = Row("r2", True, "build", "b", 2, 3, 500, "", "running")
    widths = column_widths([long_row, short_row], _HEADERS)
    start = sum(widths[:4]) + 4
    lines = render([long_row, short_row], 80)
    assert lines[1][start:start + widths[4]] == "1".rjust(widths[4])
    assert lines[2][start:start + widths[4]] == "2".rjust(widths[4])


def test_render_right_aligns_numeric_columns():
    r = Row("r1", True, "build", "b", 1, 22, 3, "", "running")
    widths = column_widths([r], _HEADERS)
    start = sum(widths[:4]) + 4
    lines = render([r], 80)
    assert lines[1][start:start + widths[4]] == "1".rjust(widths[4])
    turns_start = start + widths[4] + 1
    assert lines[1][turns_start:turns_start + widths[5]] == "22".rjust(widths[5])


def test_render_formats_the_cost_cell_as_dollars():
    rows = [Row("r1", True, "build", "b", 1, 1, 1.5, "", "running")]
    assert "$1.50" in render(rows, 80)[1]


def test_render_of_no_rows_still_renders_the_header():
    lines = render([], 40)
    assert lines[0].split()[0] == "RUN"
    assert "COST" in lines[0]


def test_render_inserts_detail_lines_after_the_expanded_row():
    rows = [
        Row("aaa", True, "build", "build", 1, 1, 1.0, "", "running"),
        Row("bbb", True, "build", "build", 1, 1, 1.0, "", "running"),
    ]
    plain = render(rows, 40)
    lines = render(rows, 40, expanded="aaa", detail_lines=("d1", "d2"))
    assert lines == [plain[0], plain[1], "  d1", "  d2", plain[2]]


def test_render_with_expanded_naming_an_absent_run_inserts_nothing():
    rows = [Row("aaa", True, "build", "build", 1, 1, 1.0, "", "running")]
    assert render(rows, 40, expanded="zzz", detail_lines=("d1",)) == render(rows, 40)


def test_render_indents_and_cuts_a_detail_line_to_width():
    rows = [Row("aaa", True, "build", "build", 1, 1, 1.0, "", "running")]
    lines = render(rows, 5, expanded="aaa", detail_lines=("abcdefgh",))
    assert lines[-1] == "  abc"


def test_tail_lines_returns_everything_when_under_the_limit():
    assert tail_lines("a\nb\n", 5) == ["a", "b"]


def test_tail_lines_keeps_only_the_last_lines_over_the_limit():
    assert tail_lines("a\nb\nc\nd\n", 2) == ["c", "d"]


def test_tail_lines_keeps_a_blank_line_in_the_tail():
    assert tail_lines("a\n\nb\n", 3) == ["a", "", "b"]


def test_status_is_stalled_at_the_stall_threshold_and_running_just_under_it():
    assert STALL_S == 90
    assert _status([], True, heartbeat_age=90) == "stalled"
    assert _status([], True, heartbeat_age=89) == "running"
    assert _status([], True) == "running"


def test_exited_wins_over_stalled_for_a_dead_run():
    assert _status([], False, heartbeat_age=500) == "exited"


def test_status_is_stalled_for_a_stale_node_call_with_no_heartbeat_signal():
    assert _status([], True, node_call_stalled=True) == "stalled"


def test_status_is_running_with_no_heartbeat_age_and_no_stale_node_call():
    assert _status([], True) == "running"


def test_row_carries_heartbeat_age_and_a_stale_one_reads_stalled():
    r = row("r1", True, [], [], [], heartbeat_age=120)
    assert (r.status, r.heartbeat_age) == ("stalled", 120)


def test_a_row_is_local_by_default():
    r = row("r1", True, [], [], [])
    assert (r.host, r.remote) == (None, False)


def test_remote_row_reads_running_at_89_seconds_and_stalled_at_90():
    assert remote_row("x-1", "h1", 89).status == "running"
    assert remote_row("x-1", "h1", 90).status == "stalled"
    assert remote_row("x-1", "h1", None).status == "running"


def test_remote_row_with_no_calls_says_starting():
    r = remote_row("x-1", "h1", 5)
    assert (r.alive, r.remote, r.host, r.phase, r.node, r.attempt, r.turns, r.cost_usd, r.verdict) == (
        True, True, "h1", "", "starting", 0, 0, 0.0, "")


def test_remote_row_reports_the_last_call_and_the_summed_turns_and_cost():
    calls = [{"node": "plan", "attempt": 1, "turns": 2, "cost_usd": 0.25}, {"node": "build", "attempt": 1, "turns": 5, "cost_usd": 0.5}]
    r = remote_row("x-1", "h1", 5, calls, "p2")
    assert (r.phase, r.node, r.attempt, r.turns, r.cost_usd) == ("p2", "build", 1, 7, 0.75)


def test_the_machine_column_follows_run_and_the_run_cell_is_the_bare_run():
    lines = render([remote_row("x-1", "h1", 5)], 200)
    assert lines[0].split()[:3] == ["RUN", "MACHINE", "PHASE"]
    assert lines[1].split()[0] == "x-1"


def test_a_local_row_shows_the_host_it_was_given():
    assert render([row("a-1", True, [], [], [], host="host-b")], 200)[1].split()[:2] == ["a-1", "host-b"]


def test_a_remote_row_shows_its_lane_host():
    assert render([remote_row("x-1", "h1", 5)], 200)[1].split()[:2] == ["x-1", "h1"]


def test_a_remote_row_with_no_host_shows_a_question_mark():
    assert render([remote_row("x-1", None, 5)], 200)[1].split()[:2] == ["x-1", "?"]


def test_a_live_row_with_a_foreign_or_expired_lease_is_fenced():
    for standing in ("fenced", "expired"):
        r = row("r1", True, [], [], [], standing=standing)
        assert r.status == "fenced"


def test_a_held_released_or_absent_lease_stays_running():
    assert [row("r1", True, [], [], [], standing=s).status for s in ("held", "released", "none")] == ["running"] * 3


def test_a_dead_process_stays_exited_whatever_the_lease_says():
    assert _status([], False, standing="fenced") == "exited"


def test_quarantined_and_budget_win_over_fenced():
    quarantined = [Event("r1", "task_quarantined", 0, {"task": "t1", "reason": "x"})]
    assert _status(quarantined, True, standing="fenced") == "quarantined"
    assert _status([Event("r1", "budget_stop", 0, {})], True, standing="fenced") == "budget"


def test_fenced_outranks_orphaned_and_stalled():
    assert _status([], True, orphaned=True, heartbeat_age=500, node_call_stalled=True, standing="fenced") == "fenced"


def test_the_rendered_status_cell_reads_fenced():
    header, line = render([row("r1", True, [], [], [], host="host-a", standing="fenced")], 200)
    assert line[header.index("STATUS"):].split()[0] == "fenced"


def _cell(lines: list[str], index: int, column: str, nxt: str) -> str:
    header = next(line for line in lines if line.startswith("RUN"))
    return lines[index][header.index(column):header.index(nxt)].strip()


def _right(lines: list[str], index: int, column: str) -> str:
    """The cell of a right-aligned column: the token ending where its header ends."""
    header = next(line for line in lines if line.startswith("RUN"))
    return lines[index][: header.index(column) + len(column)].split(" ")[-1]


def _lines(rows, width=200):
    return [line for line in render(rows, width) if line]


def test_a_held_row_shows_its_epoch():
    lines = _lines([row("r1", True, [], [], [], lease_state="held", lease_epoch=3, heartbeat_age=4, elapsed_s=125)])
    assert [_cell(lines, 1, "LEASE", "HB"), _right(lines, 1, "HB"), _right(lines, 1, "ELAPSED")] == ["held e3", "4s", "2m"]


def test_a_fenced_row_shows_its_holder():
    lines = _lines([row("r1", True, [], [], [], lease_state="fenced", lease_holder="host-b", lease_epoch=4)])
    assert _cell(lines, 1, "LEASE", "HB") == "fenced by host-b"


def test_an_expired_row_shows_expired():
    r = row("r1", True, [], [], [], lease_state="expired", lease_holder="host-a", lease_epoch=2)
    assert _cell(_lines([r]), 1, "LEASE", "HB") == "expired"
    assert r.status == "running"


def test_a_remote_row_carries_its_lane_host_as_holder_context():
    r = remote_row("x-1", "h1", 5, lease_state="held", lease_epoch=2)
    assert (r.host, r.lease_holder, r.lease_epoch) == ("h1", "h1", 2)
    assert remote_row("x-1", "h1", 5, lease_state="fenced", lease_holder="h2").lease_holder == "h2"
    assert remote_row("x-1", "h1", 5).lease_holder == ""
    lines = _lines([r])
    assert lines[1].split()[1] == "h1"
    assert _cell(lines, 1, "LEASE", "HB") == "held e2"


def test_the_heartbeat_age_reads_in_seconds_then_minutes():
    rows = [row("a", True, [], [], [], heartbeat_age=45), row("b", True, [], [], [], heartbeat_age=300),
            row("c", True, [], [], [], heartbeat_age=STALL_S)]
    lines = _lines(rows)
    assert [_right(lines, i, "HB") for i in (1, 2, 3)] == ["45s", "5m", "1m"]
    assert [_cell(lines, i, "STATUS", "LEASE") for i in (1, 2, 3)] == ["running", "stalled", "stalled"]


def test_a_row_without_a_lease_shows_a_dash_beside_one_with_a_lease():
    lines = _lines([row("a", True, [], [], [], lease_state="held", lease_epoch=1), row("b", True, [], [], [])])
    assert [_cell(lines, i, "LEASE", "HB") for i in (1, 2)] == ["held e1", "-"]
    assert [_right(lines, i, "HB") for i in (1, 2)] == ["-", "-"]


def test_a_default_row_renders_the_columns_it_always_did():
    lines = render([row("r1", True, [], [], [])], 200)
    assert [line.rstrip() for line in lines] == [
        "RUN MACHINE PHASE NODE ATT TURNS  COST VERDICT STATUS  CEIL BY",
        "r1  ?                    0     0 $0.00         running",
    ]


def test_the_once_text_carries_lease_and_heartbeat_columns_at_120_columns():
    chair = {"holder": "c1", "state": "live", "minutes_ago": 1}
    rows = [
        row("held-1", True, ["build"], [], [], host="host-a", lease_state="held", lease_epoch=3, heartbeat_age=7, elapsed_s=900),
        row("expd-1", True, ["build"], [], [], host="host-a", lease_state="expired", lease_epoch=2, heartbeat_age=200),
        row("fnc-1", True, ["build"], [], [], host="host-a", lease_state="fenced", lease_holder="host-b", lease_epoch=5),
        remote_row("rem-1", "host-c", 120, lease_state="held", lease_epoch=1),
    ]
    lines = render(rows, 120, chair)
    assert lines[0] == "chair: c1 (live, beat 1m ago)"
    header = lines[1]
    assert "LEASE" in header and "HB" in header and "ELAPSED" in header
    assert all(len(line) <= 120 for line in lines)
    body = {line.split()[0]: line for line in lines[2:]}
    assert "held e3" in body["held-1"] and "expired" in body["expd-1"] and "fenced by host-b" in body["fnc-1"]
    once = lines[1:]  # header, then rows sorted by run: expd-1, fnc-1, held-1, rem-1
    assert [_right(once, i, "HB") for i in (3, 1, 4)] == ["7s", "3m", "2m"]
    assert _right(once, 3, "ELAPSED") == "15m"
