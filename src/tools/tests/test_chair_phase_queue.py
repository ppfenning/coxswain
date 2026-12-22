"""The chair's side of the phase queue, pure: which rows it wants, what it writes, the tick action that carries it, and
the rule that keeps every old-model action off a phase initiative."""

from datetime import UTC, datetime

from agent_tools import chair_phase_queue, chair_read_phase_queue
from agent_tools.chair_plan import plan_tick
from agent_tools.chair_plan_fill import less_phase_ready
from agent_tools.chair_read_phase_queue import initiative_sets
from tests.test_chair_plan import _facts as _tick_facts
from tests.test_chair_plan import _initiative, _unstarted

NOW = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
STAMP = "2026-11-20T10:00:00Z"


def _task(id: str, phase: str, requires=()) -> dict:
    return {"id": id, "phase": phase, "needs": [], "requires": list(requires)}


def _phase_initiative(id: str = "ship", *phases: tuple[str, list[dict]], started: bool = False) -> dict:
    ready = [t for _, tasks in phases for t in tasks]
    return {
        **_unstarted(id), "started": started, "ready_tasks": ready, "lane_model": "phase", "repo": "~/src/app",
        "repo_dir": "app", "phases": [{"phase": p, "ready_tasks": tasks, "surfaces": []} for p, tasks in phases],
    }


def _stored(phase: str, *, state="ready", requires=("docker", "repo:app"), seq=0, outcome="", epoch=0, initiative="ship",
            attempts=0, lease_until=""):
    return {"initiative": initiative, "phase": phase, "state": state, "requires_json": list(requires), "band": 1,
            "seq": seq, "repo": "~/src/app", "outcome": outcome, "claim_epoch": epoch, "attempts": attempts,
            "lease_until": lease_until}


def _queue(rows=(), phase_initiatives=(), closed=(), readable=True) -> dict:
    return {"rows": list(rows), "readable": readable, "lane_prereqs": True, "phase_initiatives": list(phase_initiatives),
            "closed": list(closed)}


def _ops(changes) -> list[tuple[str, str, str]]:
    return [(c["op"], c["initiative"], c["phase"]) for c in changes]


def test_a_phase_requires_its_tasks_tokens_its_repo_and_docker_while_the_gate_is_on():
    assert chair_phase_queue.requirements(["os:macos", "os:macos"], "app", True) == ["docker", "os:macos", "repo:app"]
    assert chair_phase_queue.requirements([], "", False) == []


def test_only_phase_initiatives_get_rows_in_docket_order():
    initiatives = [
        _unstarted("old"),
        _phase_initiative("ship", ("p1", [_task("t1", "p1", ["os:macos"])]), ("p2", [_task("t2", "p2")])),
        _phase_initiative("next", ("p1", [_task("n1", "p1")])),
    ]
    rows = chair_phase_queue.rows(initiatives, lane_prereqs=False)
    assert [(r["initiative"], r["phase"], r["seq"], r["requires"]) for r in rows] == [
        ("ship", "p1", 0, ["os:macos", "repo:app"]), ("ship", "p2", 1, ["repo:app"]), ("next", "p1", 1000, ["repo:app"]),
    ]


def test_a_held_closed_or_stopped_phase_is_not_wanted():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]), ("p2", [_task("t2", "p2")]))]
    assert chair_phase_queue.rows(initiatives, True, holds={"ship"}) == []
    assert chair_phase_queue.rows(initiatives, True, closed={"ship"}) == []
    assert chair_phase_queue.rows(initiatives, True, stopped=True) == []
    assert [r["phase"] for r in chair_phase_queue.rows(initiatives, True, held_phases={("ship", "p1")})] == ["p2"]


def test_every_write_that_queues_a_phase_again_carries_the_published_sha_and_the_others_do_not():
    ops = ["insert", "reopen", "review", "rereview", "update", "withdraw", "mark_lost"]
    changes = [{"op": op, "initiative": "ship", "phase": "p1"} for op in ops]
    pinned = chair_phase_queue.pin_changes(changes, "sha-b")
    assert [c.get("cartridge_sha") for c in pinned] == ["sha-b"] * 4 + [None] * 3
    assert all("cartridge_sha" not in c for c in changes), "the planned changes are not mutated"
    assert chair_phase_queue.pin_changes(changes, None) == changes


def test_only_changes_that_queue_a_phase_to_build_ask_for_a_publish():
    def change(op):
        return {"op": op, "initiative": "ship", "phase": "p1"}

    assert chair_phase_queue.pins([change("update"), change("mark_lost"), change("rereview")])
    assert not chair_phase_queue.pins([change("update"), change("withdraw"), change("mark_lost")])
    assert not chair_phase_queue.pins([])


def test_a_new_phase_is_inserted_and_a_stored_one_left_alone():
    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1")]))], True)
    assert _ops(chair_phase_queue.changes(want, [], STAMP)) == [("insert", "ship", "p1")]
    assert chair_phase_queue.changes(want, [_stored("p1")], STAMP) == []


def test_a_ready_row_whose_order_or_requirements_moved_is_updated_and_a_claimed_one_never():
    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1", ["os:macos"])]))], True)
    assert _ops(chair_phase_queue.changes(want, [_stored("p1", seq=4)], STAMP)) == [("update", "ship", "p1")]
    held = _stored("p1", state="claimed", seq=4, attempts=1, lease_until="2026-11-20T10:00:30Z")
    assert chair_phase_queue.changes(want, [held], STAMP) == []


def test_a_held_phase_s_ready_row_is_withdrawn_and_comes_back_when_it_is_wanted_again():
    stored = [_stored("p1"), _stored("p2", state="claimed", lease_until="2026-11-20T10:00:30Z", attempts=1)]
    withdrawn = chair_phase_queue.changes([], stored, STAMP, holds={"ship"})
    assert [(c["op"], c["phase"], c["reason"]) for c in withdrawn] == [("withdraw", "p1", "its initiative is held")]
    assert _ops(chair_phase_queue.changes([], [_stored("p1")], STAMP, closed={"ship"})) == [("withdraw", "ship", "p1")]
    assert _ops(chair_phase_queue.changes([], [_stored("p1")], STAMP, stopped=True)) == [("withdraw", "ship", "p1")]
    assert chair_phase_queue.changes([], [_stored("p1")], STAMP) == []  # not wanted, but nothing withholds it
    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1")]))], True)
    (back,) = chair_phase_queue.changes(want, [_stored("p1", state="cancelled", epoch=2)], STAMP)
    assert (back["op"], back["epoch"]) == ("reopen", 2)


def test_a_finished_phase_ready_again_is_reopened_unless_it_ran_out_of_attempts():
    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1")]))], True)
    (reopen,) = chair_phase_queue.changes(want, [_stored("p1", state="finished", outcome="quarantined", epoch=3)], STAMP)
    assert (reopen["op"], reopen["epoch"]) == ("reopen", 3)
    assert chair_phase_queue.changes(want, [_stored("p1", state="finished", outcome="failed", epoch=3)], STAMP) == []


def test_a_phase_whose_claims_ran_out_is_finished_failed_and_never_reopened():
    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1")]))], True)
    lapsed = _stored("p1", state="claimed", attempts=3, epoch=3, lease_until="2026-11-20T09:00:00Z")
    (change,) = chair_phase_queue.changes(want, [lapsed], STAMP)
    assert (change["op"], change["phase"]) == ("exhaust", "p1")
    live = {**lapsed, "lease_until": "2026-11-20T10:00:30Z"}
    assert chair_phase_queue.changes(want, [live], STAMP) == []  # its holder may still finish it


def test_the_tick_plans_one_queue_action_only_while_the_store_lacks_a_row():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")])), _unstarted("b")]
    queued = plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": _queue()}, NOW)
    (action,) = [a for a in queued if a["kind"] == "queue_phases"]
    assert [(c["op"], c["initiative"], c["phase"], c["requires"]) for c in action["changes"]] == [
        ("insert", "ship", "p1", ["docker", "repo:app"]),
    ]
    assert [a["initiative"] for a in queued if a["kind"] == "launch_epic"] == ["b"]
    held = _queue([_stored("p1")])
    assert not [a for a in plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": held}, NOW) if a["kind"] == "queue_phases"]
    assert not [a for a in plan_tick(_tick_facts(initiatives=initiatives), NOW) if a["kind"] == "queue_phases"]


def test_the_tick_withdraws_a_held_initiative_s_phase():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]))]
    facts = {**_tick_facts(initiatives=initiatives, held_initiatives=["ship"]), "phase_queue": _queue([_stored("p1")])}
    (action,) = [a for a in plan_tick(facts, NOW) if a["kind"] == "queue_phases"]
    assert _ops(action["changes"]) == [("withdraw", "ship", "p1")]


def test_the_tick_withdraws_the_ready_row_of_a_phase_whose_every_task_is_dropped():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]), ("p2", [_task("t2", "p2")]))]
    dropped = [{"initiative": "ship", "phase": "p1", "task_id": "t1", "state": "dropped"}]
    queue = {**_queue([_stored("p1"), _stored("p2", seq=1)]), "tasks": dropped}
    (action,) = [a for a in plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": queue}, NOW) if a["kind"] == "queue_phases"]
    assert [o for o in _ops(action["changes"]) if o[0] == "withdraw"] == [("withdraw", "ship", "p1")]  # p2 only moves up


def test_only_a_phase_with_every_task_dropped_is_listed():
    def row(phase, state, task_id):
        return {"initiative": "ship", "phase": phase, "task_id": task_id, "state": state}

    tasks = [row("p1", "dropped", "a"), row("p1", "dropped", "b"), row("p2", "dropped", "c"), row("p2", "ready", "d")]
    assert chair_phase_queue.dropped_phases(tasks) == frozenset({("ship", "p1")})
    assert chair_phase_queue.dropped_phases([]) == frozenset()


def test_a_phase_with_a_dropped_and_a_ready_task_keeps_its_ready_row():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t2", "p1")]))]
    tasks = [{"initiative": "ship", "phase": "p1", "task_id": "t1", "state": "dropped"},
             {"initiative": "ship", "phase": "p1", "task_id": "t2", "state": "ready"}]
    queue = {**_queue([_stored("p1")]), "tasks": tasks}
    planned = plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": queue}, NOW)
    assert not [a for a in planned if a["kind"] == "queue_phases"]


def test_no_old_model_action_is_planned_for_a_phase_initiative():
    """A started phase initiative with ready work, and quarantines in it and in a phase initiative the docket does not
    list: the old model would clear its branches and relaunch it, retry one task and rescue another. None of that is
    planned; an old-model initiative beside them still gets each."""
    phase = _phase_initiative("ship", ("p1", [_task("t1", "p1")]), started=True)
    quarantines = [
        {"task_id": "q1", "initiative": "gone", "cause": "harness", "harness_failures": 1, "has_patch": False, "rescue_failed": False},
        {"task_id": "q2", "initiative": "ship", "cause": "harness", "harness_failures": 1, "has_patch": True, "rescue_failed": False},
        {"task_id": "q3", "initiative": "old", "cause": "harness", "harness_failures": 1, "has_patch": False, "rescue_failed": False},
    ]
    facts = {
        **_tick_facts(initiatives=[phase, _initiative("old")], run_exited={"ship": True, "old": True}, quarantines=quarantines),
        "phase_queue": _queue(phase_initiatives=["gone", "ship"]),
    }
    actions = plan_tick(facts, NOW)
    old_model = [a for a in actions if a["kind"] in chair_phase_queue.OLD_MODEL_KINDS]
    assert {a.get("initiative") for a in old_model} == {"old"}, actions
    assert any(a["kind"] == "queue_phases" for a in actions)
    unguarded = plan_tick({**facts, "phase_queue": _queue(phase_initiatives=[])}, NOW)
    assert {"gone"} <= {a.get("initiative") for a in unguarded if a["kind"] in chair_phase_queue.OLD_MODEL_KINDS}


def test_the_phase_model_is_read_from_the_docket_and_from_the_store_rows():
    facts = {**_tick_facts(initiatives=[_phase_initiative("ship"), _unstarted("b")]), "phase_queue": _queue(phase_initiatives=["gone"])}
    assert chair_phase_queue.phase_model_ids(facts) == {"ship", "gone"}
    actions = [{"kind": "relaunch", "initiative": "ship"}, {"kind": "relaunch", "initiative": "b"}, {"kind": "unlaunched", "initiative": "ship"}]
    assert chair_phase_queue.withhold_old_model(actions, {"ship"}) == actions[1:]


def test_initiative_rows_name_the_phase_ones_and_the_closed_ones():
    heads = [
        {"kind": "initiative", "initiative": "a", "state": "todo", "extra": {"lane_model": "phase"}},
        {"kind": "initiative", "initiative": "b", "state": "done", "extra": {}},
        {"kind": "initiative", "initiative": "c", "state": "dropped", "extra": {"lane_model": "phase"}},
    ]
    assert initiative_sets(heads) == (["a", "c"], ["b", "c"])
    assert initiative_sets([{"kind": "task", "initiative": "a", "state": "done", "extra": {"lane_model": "phase"}}]) == ([], [])


def test_an_unreadable_queue_plans_no_write_and_still_keeps_the_old_model_off_its_initiatives():
    """The queue table could not be read: no queue change. The phase model is known from the tick's own work-item
    rows, so a phase initiative still gets no relaunch."""
    phase = _phase_initiative("ship", ("p1", [_task("t1", "p1")]), started=True)
    facts = {
        **_tick_facts(initiatives=[phase], run_exited={"ship": True}),
        "phase_queue": _queue(phase_initiatives=["ship"], readable=False),
    }
    actions = plan_tick(facts, NOW)
    assert not [a for a in actions if a["kind"] == "queue_phases"]
    assert not [a for a in actions if a["kind"] in chair_phase_queue.OLD_MODEL_KINDS]


def test_a_reopened_phase_with_three_spent_claims_is_reopened_not_exhausted():
    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1")]))], True)
    done = _stored("p1", state="finished", outcome="approved", epoch=3, attempts=3)
    assert _ops(chair_phase_queue.changes(want, [done], STAMP)) == [("reopen", "ship", "p1")]


def test_the_idle_count_leaves_out_a_phase_initiative_a_worker_is_running():
    """The docket entry of an initiative with a live run is passed too (`gather_facts` passes the whole docket), so a
    worker holding one phase does not make the initiative's other ready tasks read as idle work."""
    live = _phase_initiative("ship", ("p2", [_task("t2", "p2"), _task("t3", "p2")]))
    inputs = {"free_lanes": 2, "ready": 3, "queued": 0, "open_signature": None}
    assert less_phase_ready(inputs, [live, _unstarted("b")])["ready"] == 1


def _tasks(*specs) -> list[dict]:
    return [{"initiative": "ship", "task_id": t, "phase": p, "state": s, "merged_commit": m} for t, p, s, m in specs]


def _rollups(*specs) -> list[dict]:
    return [{"initiative": "ship", "phase": p, "task_id": t, "subject_sha": sha} for t, p, sha in specs]


def test_a_phase_finished_approved_approves_its_tasks_at_their_last_roll_up_commits():
    stored = [_stored("p1", state="finished", outcome="approved"), _stored("p2", state="finished", outcome="quarantined")]
    tasks = _tasks(("t2", "p1", "ready", ""), ("t1", "p1", "approved", "a1"), ("t3", "p1", "ready", ""),
                   ("t5", "p1", "approved", ""), ("t6", "p1", "done", ""), ("t4", "p2", "ready", ""))
    rollups = _rollups(("t2", "p1", "old"), ("t2", "p1", "b2"), ("t1", "p1", "a1"), ("t5", "p1", "e5"),
                       ("t6", "p1", "f6"), ("t4", "p2", "d4"))
    # t1 is approved at its commit already, t3 has none on the branch, t6 is done, and p2's review quarantined it.
    # t5 was left approved with no merged_commit: it is approved again, at its commit.
    assert chair_phase_queue.approvals(stored, tasks, rollups) == [
        {"initiative": "ship", "phase": "p1", "task_id": "t2", "commit": "b2"},
        {"initiative": "ship", "phase": "p1", "task_id": "t5", "commit": "e5"},
    ]


def test_a_commit_is_the_roll_up_of_the_tasks_own_phase():
    stored = [_stored("p1", state="finished", outcome="approved")]
    rollups = _rollups(("t1", "p2", "other-phase"))
    assert chair_phase_queue.approvals(stored, _tasks(("t1", "p1", "ready", "")), rollups) == []


def test_the_tick_approves_an_approved_phases_tasks_and_does_not_reopen_it_meanwhile():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]))]
    queue = {**_queue([_stored("p1", state="finished", outcome="approved")]),
             "tasks": _tasks(("t1", "p1", "ready", "")), "rollups": _rollups(("t1", "p1", "a1"))}
    planned = plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": queue}, NOW)
    (approve,) = [a for a in planned if a["kind"] == "approve_phase_tasks"]
    assert approve["approvals"] == [{"initiative": "ship", "phase": "p1", "task_id": "t1", "commit": "a1"}]
    assert not [a for a in planned if a["kind"] == "queue_phases"]
    settled = {**queue, "tasks": _tasks(("t1", "p1", "approved", "a1"))}
    again = plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": settled}, NOW)
    assert not [a for a in again if a["kind"] == "approve_phase_tasks"]


def test_a_phase_an_older_worker_parked_built_is_queued_again_for_its_lane_to_review():
    """L1's interim park is gone: a `built` row left by an older worker needs no review round to be claimable again."""
    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1")]))], True)
    built = _stored("p1", state="built", epoch=4)
    (review,) = chair_phase_queue.changes(want, [built], STAMP)
    assert (review["op"], review["phase"], review["epoch"]) == ("review", "p1", 4)
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]))]
    (action,) = [a for a in plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": _queue([built])}, NOW)
                 if a["kind"] == "queue_phases"]
    assert _ops(action["changes"]) == [("review", "ship", "p1")]


def test_a_built_row_an_old_worker_keeps_parking_is_exhausted_once_the_requeues_spend_its_attempts():
    """The requeue costs an attempt in the store (`store_phases._apply`'s `review`): once they are spent, the row the
    last requeue left ready is finished failed, not requeued or claimed again."""
    from harness import phase_pick

    want = chair_phase_queue.rows([_phase_initiative("ship", ("p1", [_task("t1", "p1")]))], True)
    spent = _stored("p1", state="ready", epoch=3, attempts=phase_pick.MAX_ATTEMPTS)
    (exhaust,) = chair_phase_queue.changes(want, [spent], STAMP)
    assert (exhaust["op"], exhaust["phase"]) == ("exhaust", "p1")


def test_a_phase_its_review_quarantined_quarantines_its_open_tasks_with_the_round_s_reason():
    stored = {**_stored("p1", state="finished", outcome="quarantined"), "run_id": "ship.p1-7",
              "reason": "the phase review quarantined it in round 3: revision budget spent"}
    tasks = _tasks(("t1", "p1", "ready", ""), ("t2", "p1", "approved", "a2"), ("t3", "p1", "in_progress", ""),
                   ("t4", "p2", "ready", ""), ("t5", "p1", "blocked", ""))
    changes = chair_phase_queue.quarantines([stored], tasks)
    assert [(c["op"], c["task_id"], c["from"]) for c in changes] == [
        ("quarantine_task", "t1", "ready"), ("quarantine_task", "t3", "in_progress")]
    assert changes[0]["mark_key"] == "quarantine_mark" and changes[0]["mark"] == {
        "cause": "review", "reason": "the phase review quarantined it in round 3: revision budget spent",
        "run": "ship.p1-7"}
    assert chair_phase_queue.quarantines([{**stored, "outcome": "failed"}], tasks) == []  # a failed smoke is not one


def test_the_tick_quarantines_a_quarantined_phase_s_tasks_and_does_not_reopen_it_meanwhile():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]))]
    stored = {**_stored("p1", state="finished", outcome="quarantined"), "reason": "goal missed", "run_id": "ship.p1-2"}
    queue = {**_queue([stored]), "tasks": _tasks(("t1", "p1", "ready", ""))}
    (action,) = [a for a in plan_tick({**_tick_facts(initiatives=initiatives), "phase_queue": queue}, NOW)
                 if a["kind"] == "queue_phases"]
    assert _ops(action["changes"]) == [("quarantine_task", "ship", "p1")]  # no reopen while its task waits
    settled = {**queue, "tasks": _tasks(("t1", "p1", "quarantined", ""))}
    again = plan_tick({**_tick_facts(initiatives=[]), "phase_queue": settled}, NOW)
    assert not [a for a in again if a["kind"] == "queue_phases"]


def _lost(phase="p1", *, epoch=1, lease_until="2026-11-20T09:59:00Z", reason="", attempts=1):
    return {**_stored(phase, state="claimed", epoch=epoch, attempts=attempts, lease_until=lease_until),
            "claimed_by": "a", "run_id": f"ship.{phase}-{epoch}", "reason": reason}


def test_a_lapsed_claim_is_planned_as_its_mark_carrying_its_notice_and_a_live_or_exhausted_one_never():
    from harness import phase_pick

    lost = _lost()
    why = phase_pick.lost_reason(lost)
    (action,) = chair_phase_queue.lost_runs([lost], STAMP)
    assert action["kind"] == "queue_phases" and action["changes"] == [
        {"op": "mark_lost", "initiative": "ship", "phase": "p1", "epoch": 1, "reason": why}]
    assert action["notice"] == {"kind": "needs_chair", "initiative": "ship", "phase": "p1",
                                "cause": chair_phase_queue.RUN_LOST_CAUSE, "claim_epoch": 1, "worker": "a",
                                "run": "ship.p1-1", "reason": why, "command": ["cox", "worker", "status"]}
    # Marked: nothing more for that claim. A later claim of the phase that is lost too is a new epoch.
    assert chair_phase_queue.lost_runs([{**lost, "reason": why}], STAMP) == []
    assert [a["notice"]["claim_epoch"] for a in chair_phase_queue.lost_runs([_lost(epoch=2)], STAMP)] == [2]
    live = _lost(lease_until="2026-11-20T10:00:30Z")
    exhausted = _lost(attempts=3)
    assert chair_phase_queue.lost_runs([live, exhausted, _stored("p2")], STAMP) == []


def test_the_tick_plans_a_lost_run_s_mark_apart_with_its_notice_and_no_notice_of_its_own():
    lost = _lost()
    queued = plan_tick({**_tick_facts(initiatives=[]), "phase_queue": _queue([lost])}, NOW)
    (action,) = [a for a in queued if a["kind"] == "queue_phases"]
    assert _ops(action["changes"]) == [("mark_lost", "ship", "p1")]
    assert action["notice"]["reason"].startswith("run lost: a's claim at epoch 1")
    assert not [a for a in queued if a.get("cause") == chair_phase_queue.RUN_LOST_CAUSE]  # told only once marked
    marked = {**lost, "reason": action["changes"][0]["reason"]}
    after = plan_tick({**_tick_facts(initiatives=[]), "phase_queue": _queue([marked])}, NOW)
    assert not [a for a in after if a["kind"] == "queue_phases"]


def _claimed_store(tmp_path, store_at):
    """A store (the sqlite double) the chair's executor reaches, holding ship/p1 claimed by `a` at epoch 1."""
    from harness import store_phases
    from harness.store_migrate import open_store

    url = f"sqlite:///{tmp_path / 'cox.db'}"
    store_at(url)
    conn = open_store(url, STAMP)
    store_phases.apply_changes(conn, [{"op": "insert", "initiative": "ship", "phase": "p1", "requires": []}], "chair")
    claim = store_phases.claim_next(conn, "a", [], 1)
    store_phases.set_run(conn, claim, "a", "ship.p1-1")
    return conn, claim


def _execute(action, tmp_path):
    from types import SimpleNamespace

    from agent_tools.chair_exec_act import _queue_phases

    return _queue_phases(action, SimpleNamespace(runs_dir=tmp_path))


def _lapse(conn, until="2000-01-01T00:00:00Z"):
    conn.execute("UPDATE phase_queue SET lease_until = ? WHERE initiative = 'ship' AND phase = 'p1'", (until,))


def test_the_notice_is_told_only_when_the_mark_changed_the_row_and_once(tmp_path, store_at):
    from harness import store_phases

    conn, _ = _claimed_store(tmp_path, store_at)
    try:
        _lapse(conn)
        (action,) = chair_phase_queue.lost_runs([store_phases.get_row(conn, "ship", "p1")], STAMP)
        done = _execute(action, tmp_path)
        assert done["status"] == "done" and done["needs_chair"] == action["notice"]
        assert store_phases.get_row(conn, "ship", "p1")["reason"] == action["notice"]["reason"]
        again = _execute(action, tmp_path)  # a repeat of the same mark changes nothing, and tells nothing
        assert again["status"] == "done" and "needs_chair" not in again
    finally:
        conn.close()


def test_no_notice_when_another_worker_claimed_the_phase_before_the_mark(tmp_path, store_at):
    from harness import store_phases

    conn, _ = _claimed_store(tmp_path, store_at)
    try:
        _lapse(conn)
        (action,) = chair_phase_queue.lost_runs([store_phases.get_row(conn, "ship", "p1")], STAMP)
        taken = store_phases.claim_next(conn, "b", [], 1)  # B re-claims between the tick's read and its write
        assert taken is not None and taken.epoch == 2
        done = _execute(action, tmp_path)
        assert done["status"] == "done" and "needs_chair" not in done
        row = store_phases.get_row(conn, "ship", "p1")
        assert (row["claimed_by"], row["claim_epoch"], row["reason"]) == ("b", 2, "")
    finally:
        conn.close()


def test_no_notice_for_a_live_claim_when_the_chair_s_clock_runs_ahead(tmp_path, store_at):
    from harness import store_phases

    conn, claim = _claimed_store(tmp_path, store_at)
    try:
        row = store_phases.get_row(conn, "ship", "p1")
        ahead = "2099-01-01T00:00:00Z"  # the chair's clock, far past the lease by its own reckoning
        (action,) = chair_phase_queue.lost_runs([row], ahead)
        done = _execute(action, tmp_path)
        assert done["status"] == "done" and "needs_chair" not in done
        assert store_phases.get_row(conn, "ship", "p1")["reason"] == ""  # by the store's clock it is still the worker's
        assert store_phases.held(conn, "ship", "p1", "a", claim.epoch)
    finally:
        conn.close()


def _spent(reason_told=False, state="ready"):
    from harness import phase_pick

    why = phase_pick.with_refunds(f"{phase_pick.GAVE_UP} (silent); tasks left ready", phase_pick.LOST_REFUNDS,
                                  told=reason_told)
    return {**_stored("p1", state=state), "reason": why}


def test_a_phase_whose_lost_lanes_spent_their_refunds_is_planned_as_its_told_mark_with_its_notice():
    from harness import phase_pick

    row = _spent()
    (action,) = chair_phase_queue.gave_up_alarms([row])
    told = phase_pick.with_refunds(row["reason"], phase_pick.LOST_REFUNDS, told=True)
    assert action["changes"] == [{"op": "tell_gave_up", "initiative": "ship", "phase": "p1", "seen": row["reason"],
                                  "reason": told}]
    assert action["notice"] == {"kind": "needs_chair", "initiative": "ship", "phase": "p1",
                                "cause": chair_phase_queue.GAVE_UP_CAUSE, "reason": row["reason"],
                                "command": ["cox", "worker", "status"]}
    assert chair_phase_queue.gave_up_alarms([_spent(reason_told=True), _spent(state="claimed"), _stored("p2")]) == []
    queued = plan_tick({**_tick_facts(initiatives=[]), "phase_queue": _queue([row])}, NOW)
    assert [a["changes"][0]["op"] for a in queued if a.get("notice")] == ["tell_gave_up"]
    assert not [a for a in queued if a.get("cause") == chair_phase_queue.GAVE_UP_CAUSE]  # told only once marked


def test_the_gave_up_notice_is_told_once(tmp_path, store_at):
    from harness import phase_pick, store_phases

    conn, claim = _claimed_store(tmp_path, store_at)
    try:
        why = phase_pick.with_refunds(f"{phase_pick.GAVE_UP} (silent); tasks left ready", phase_pick.LOST_REFUNDS)
        assert store_phases.release(conn, claim, "a", why, 60, refund=True)
        (action,) = chair_phase_queue.gave_up_alarms([store_phases.get_row(conn, "ship", "p1")])
        done = _execute(action, tmp_path)
        assert done["status"] == "done" and done["needs_chair"] == action["notice"]
        again = _execute(action, tmp_path)  # a repeat of the same mark changes nothing, and tells nothing
        assert again["status"] == "done" and "needs_chair" not in again
        assert chair_phase_queue.gave_up_alarms([store_phases.get_row(conn, "ship", "p1")]) == []  # next tick: told
    finally:
        conn.close()


CAP_ROUNDS = [
    {"round": 1, "verdict": "revise", "reason": "dup", "head_sha": "h1", "decided_at": "2026-11-20T08:00:00Z"},
    {"round": 2, "verdict": "revise", "reason": "dup", "head_sha": "h2", "decided_at": "2026-11-20T08:30:00Z"},
    {"round": 3, "verdict": "quarantine", "reason": "revision budget spent: dup", "head_sha": "h3",
     "decided_at": "2026-11-20T09:00:00Z"},
]
OURS = {"Cox-Initiative": ["ship"], "Cox-Phase": ["p1"]}


def test_a_cap_quarantine_whose_branch_gained_a_phase_commit_is_queued_for_one_final_review():
    stored = [_stored("p1", state="finished", outcome="quarantined", epoch=2)]
    moved = {"ship/p1": [{"sha": "h4" * 6, "at": "2026-11-20T09:30:00Z", "trailers": OURS}]}
    assert chair_phase_queue.final_reviews(stored, {"ship/p1": CAP_ROUNDS}, moved) == [
        {"op": "final_review", "initiative": "ship", "phase": "p1", "epoch": 2, "round": 3,
         "reason": "the branch moved to h4h4h4h4h4h4 after round 3 quarantined it at the revision cap: one final "
                   "review of the new tip"}]
    foreign = {"ship/p1": [{"sha": "h4", "at": "2026-11-20T09:30:00Z", "trailers": {"Cox-Phase": ["p2"]}}]}
    assert chair_phase_queue.final_reviews(stored, {"ship/p1": CAP_ROUNDS}, foreign) == []
    assert chair_phase_queue.final_reviews(stored, {"ship/p1": CAP_ROUNDS}, {}) == []  # the branch did not move
    granted = [*CAP_ROUNDS, {"round": 4, "verdict": "final review", "reason": "moved"}]
    assert chair_phase_queue.final_reviews(stored, {"ship/p1": granted}, moved) == []  # granted once already
    goal = [{**CAP_ROUNDS[2], "round": 1, "reason": "the goal is missed"}]
    assert chair_phase_queue.final_reviews(stored, {"ship/p1": goal}, moved) == []  # not at the cap
    approved = [_stored("p1", state="finished", outcome="approved", epoch=2)]
    assert chair_phase_queue.final_reviews(approved, {"ship/p1": CAP_ROUNDS}, moved) == []


def _git(fetch=0, log=(0, "")):
    """A fake `git` for `cap_commits`: the fetch answers `fetch`, the log answers `log`."""
    return lambda argv: (fetch, "") if "fetch" in argv else log


def _repo(initiative):
    return "repos/ship" if initiative == "ship" else ""


def test_cap_commits_lists_the_commits_a_cap_quarantine_s_branch_gained_and_leaves_out_what_cannot_be_read():
    rounds = {"ship/p1": CAP_ROUNDS}
    moved = "h4\x1f2026-11-20T09:30:00Z\x1fCox-Initiative: ship\nCox-Phase: p1\n\x1e"
    assert chair_read_phase_queue.cap_commits(rounds, _repo, _git(log=(0, moved))) == {
        "ship/p1": [{"sha": "h4", "at": "2026-11-20T09:30:00Z", "trailers": OURS}]}
    assert chair_read_phase_queue.cap_commits(rounds, _repo, _git(log=(0, ""))) == {"ship/p1": []}  # not moved
    assert chair_read_phase_queue.cap_commits(rounds, _repo, _git(fetch=128)) == {}  # fetch failed
    assert chair_read_phase_queue.cap_commits(rounds, _repo, _git(log=(128, ""))) == {}  # log failed
    assert chair_read_phase_queue.cap_commits({"other/p1": CAP_ROUNDS}, _repo, _git(log=(0, moved))) == {}  # no repo


def test_cap_commits_without_a_fetch_reads_the_ref_the_last_fetch_left():
    seen: list[list[str]] = []

    def git(argv):
        seen.append(argv)
        return (0, "h4\x1f2026-11-20T09:30:00Z\x1fCox-Initiative: ship\nCox-Phase: p1\n\x1e") if "log" in argv else (0, "")

    found = chair_read_phase_queue.cap_commits({"ship/p1": CAP_ROUNDS}, _repo, git, fetch=False)
    assert found == {"ship/p1": [{"sha": "h4", "at": "2026-11-20T09:30:00Z", "trailers": OURS}]}
    assert not [argv for argv in seen if "fetch" in argv]


def test_a_quarantine_older_than_a_day_shows_under_needs_you_flagged_when_its_tip_moved():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    row = {"initiative": "ship", "phase": "p1", "state": "finished", "outcome": "quarantined",
           "updated_at": "2026-11-20T09:00:00Z", "reason": "revision budget spent: dup"}
    moved = {"ship/p1": [{"sha": "h4", "at": "2026-11-20T09:30:00Z", "trailers": OURS}]}
    assert chair_phase_queue.needs_you([row], {"ship/p1": CAP_ROUNDS}, moved, now) == [
        "ship/p1: quarantined 19d ago [tip moved: `cox worker reopen ship/p1` queues its final review]: "
        "revision budget spent: dup"]
    assert chair_phase_queue.needs_you([row], {"ship/p1": CAP_ROUNDS}, {}, now) == [
        "ship/p1: quarantined 19d ago: revision budget spent: dup"]  # no commits read: shown, unflagged
    fresh = {**row, "updated_at": "2026-12-09T00:00:00Z"}
    assert chair_phase_queue.needs_you([fresh], {"ship/p1": CAP_ROUNDS}, moved, now) == []  # under a day
    assert chair_phase_queue.needs_you([{**row, "outcome": "approved"}], {}, moved, now) == []
