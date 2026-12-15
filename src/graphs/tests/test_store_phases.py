"""`store_phases` against a real store (sqlite, and Postgres when COXSWAIN_TEST_PG_URL names one): the chair's writes,
the claim, the heartbeat, the fenced finish and release, and the registry. Times are the store's own, so a lapsed lease
is made by writing a past `lease_until` into the row, as the store's clock moving past it would leave it."""

import threading

import pytest

from harness import store_phases
from harness.store_migrate import open_store
from harness.store_phases import Claim
from harness.store_write import upsert_work_item

AT = "2026-11-20T00:00:00Z"
PAST = "2000-01-01T00:00:00Z"


def _change(phase="p1", *, op="insert", requires=(), seq=0, **extra):
    return {"op": op, "initiative": "ship", "phase": phase, "kind": "build", "repo": "~/src/app",
            "requires": list(requires), "band": 1, "seq": seq, **extra}


@pytest.fixture
def conn(store_url):
    c = open_store(store_url, AT)
    yield c
    c.close()


def _set(conn, phase, **columns):
    p = conn.dialect.placeholder
    sets = ", ".join(f"{k} = {p}" for k in columns)
    conn.execute(f"UPDATE phase_queue SET {sets} WHERE initiative = {p} AND phase = {p}", (*columns.values(), "ship", phase))


def test_the_chair_insert_is_a_ready_row_and_a_repeat_writes_nothing(conn):
    assert store_phases.apply_changes(conn, [_change(requires=["docker", "repo:app"])], "chair-loop") == 1
    assert store_phases.apply_changes(conn, [_change(requires=["docker", "repo:app"])], "chair-loop") == 0
    row = store_phases.get_row(conn, "ship", "p1")
    assert row is not None
    assert (row["state"], row["requires_json"], row["claim_epoch"], row["attempts"]) == ("ready", ["docker", "repo:app"], 0, 0)
    assert row["queued_at"] == row["ready_at"] and row["queued_at"].endswith("Z")


def test_an_update_never_touches_a_claimed_row(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    assert store_phases.apply_changes(conn, [_change(op="update", seq=7)], "chair-loop") == 1
    assert store_phases.get_row(conn, "ship", "p1")["seq"] == 7
    assert store_phases.claim_next(conn, "w1", [], 1) is not None
    assert store_phases.apply_changes(conn, [_change(op="update", seq=9, requires=["os:macos"])], "chair-loop") == 0
    assert store_phases.get_row(conn, "ship", "p1")["seq"] == 7


def test_a_claim_takes_the_first_row_the_worker_meets_and_counts_the_attempt(conn):
    store_phases.apply_changes(conn, [_change("mac", requires=["os:macos"]), _change("any", seq=1)], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", ["os:linux"], 1)
    assert claim is not None and (claim.phase, claim.epoch) == ("any", 1)
    row = store_phases.get_row(conn, "ship", "any")
    assert (row["state"], row["claimed_by"], row["attempts"], row["lease_until"]) == ("claimed", "w1", 1, claim.lease_until)
    assert store_phases.claim_next(conn, "w1", ["os:linux"], 1) is None  # the macOS phase stays ready
    assert store_phases.get_row(conn, "ship", "mac")["state"] == "ready"
    assert store_phases.claim_next(conn, "w2", ["os:macos"], 1).phase == "mac"


def test_no_free_lane_claims_nothing(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    assert store_phases.claim_next(conn, "w1", [], 0) is None
    assert store_phases.get_row(conn, "ship", "p1")["state"] == "ready"


def test_a_heartbeat_renews_only_the_claim_it_holds(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.heartbeat(conn, claim, "w1") is not None
    assert store_phases.heartbeat(conn, claim, "w2") is None
    stale = Claim(claim.initiative, claim.phase, claim.epoch - 1, claim.lease_until, claim.row)
    assert store_phases.heartbeat(conn, stale, "w1") is None


def test_a_lapsed_claim_is_claimed_again_and_the_stale_worker_writes_nothing(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    first = store_phases.claim_next(conn, "w1", [], 1)
    _set(conn, "p1", lease_until=PAST)
    assert store_phases.heartbeat(conn, first, "w1") is None  # a lapsed lease is never revived
    second = store_phases.claim_next(conn, "w2", [], 1)
    assert second is not None and second.epoch == first.epoch + 1
    assert not store_phases.finish(conn, first, "w1", "approved", "late")
    assert not store_phases.release(conn, first, "w1", "late", 60)
    assert not store_phases.set_run(conn, first, "w1", "ship.p1-9")
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["claimed_by"], row["claim_epoch"], row["attempts"], row["run_id"]) == ("claimed", "w2", 2, 2, "")


def test_finish_closes_the_claim_once(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.set_run(conn, claim, "w1", "ship.p1-1")
    assert store_phases.finish(conn, claim, "w1", "approved", "every task of the phase is approved")
    assert not store_phases.finish(conn, claim, "w1", "approved", "again")
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["outcome"], row["lease_until"], row["run_id"]) == ("finished", "approved", "", "ship.p1-1")
    assert store_phases.claim_next(conn, "w1", [], 1) is None


def test_a_reopen_needs_the_finish_the_chair_saw(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.finish(conn, claim, "w1", "quarantined", "t1 quarantined")
    assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=0)], "chair-loop") == 0
    assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=1)], "chair-loop") == 1
    assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=1)], "chair-loop") == 0
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["outcome"], row["attempts"]) == ("ready", "", 0)


def test_a_reopened_phase_starts_a_new_episode_even_after_three_claims(conn):
    """An approved phase that took three claims, then got new work: the reopen is claimable at once, not exhausted."""
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    for epoch in (1, 2, 3):
        claim = store_phases.claim_next(conn, "w1", [], 1)
        if epoch < 3:
            store_phases.release(conn, claim, "w1", "tasks left ready", 0)
    store_phases.finish(conn, claim, "w1", "approved", "every task of the phase is approved")
    _set(conn, "p1", ready_at="2999-01-01T00:00:00Z")  # a backoff left behind is cleared too
    assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=3)], "chair-loop") == 1
    assert store_phases.get_row(conn, "ship", "p1")["attempts"] == 0
    again = store_phases.claim_next(conn, "w2", [], 1)
    assert again is not None and (again.epoch, again.row["attempts"]) == (4, 1)


def test_a_release_waits_out_its_backoff_before_another_claim(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.release(conn, claim, "w1", "tasks left ready", 60)
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["claimed_by"], row["attempts"], row["reason"]) == ("ready", "", 1, "tasks left ready")
    assert row["ready_at"] > row["updated_at"]
    assert store_phases.claim_next(conn, "w2", [], 1) is None
    _set(conn, "p1", ready_at=PAST)
    assert store_phases.claim_next(conn, "w2", [], 1).epoch == 2


def test_live_claims_are_the_unlapsed_ones(conn):
    store_phases.apply_changes(conn, [_change("a"), _change("b", seq=1)], "chair-loop")
    store_phases.claim_next(conn, "w1", [], 1)
    store_phases.claim_next(conn, "w2", [], 1)
    _set(conn, "b", lease_until=PAST)
    assert [r["phase"] for r in store_phases.live_claims(conn)] == ["a"]


def test_the_registry_row_is_the_worker_s_own_and_a_repeat_keeps_its_start(conn):
    first = store_phases.register(conn, "w1", ["os:linux", "docker", "docker"], 2, "up", "1.0", {"lane": []}, machine_id="m1")
    again = store_phases.register(conn, "w1", ["os:linux"], 2, "up", "1.0", {}, machine_id="m1")
    assert (first.verdict, again.verdict) == ("new", "same")
    assert first.row is not None and again.row is not None
    assert again.row["started_at"] == first.row["started_at"]
    store_phases.register(conn, "w1", ["os:linux"], 0, "stopping", "1.0", {}, machine_id="m1")
    (row,) = store_phases.list_workers(conn)
    assert (row["name"], row["capabilities_json"], row["lanes"], row["state"], row["machine_id"]) == (
        "w1", ["os:linux"], 0, "stopping", "m1")
    assert first.row["capabilities_json"] == ["docker", "os:linux"]


def _workers_set(conn, name, **columns):
    p = conn.dialect.placeholder
    sets = ", ".join(f"{k} = {p}" for k in columns)
    conn.execute(f"UPDATE workers SET {sets} WHERE name = {p}", (*columns.values(), name))


def test_another_machine_s_live_row_of_the_same_name_is_never_taken_over(conn):
    store_phases.register(conn, "devbox", ["docker"], 2, "up", "1.0", {}, machine_id="laptop")
    refused = store_phases.register(conn, "devbox", ["os:macos"], 1, "up", "2.0", {}, machine_id="desk")
    assert (refused.verdict, refused.ok, refused.row) == ("refused", False, None)
    assert refused.prior is not None and refused.prior["machine_id"] == "laptop"
    stopping = store_phases.register(conn, "devbox", [], 0, "stopping", "2.0", {}, machine_id="desk")
    assert not stopping.ok, "nor is it marked stopping by the other machine"
    (row,) = store_phases.list_workers(conn)
    assert (row["machine_id"], row["capabilities_json"], row["state"], row["version"]) == ("laptop", ["docker"], "up", "1.0")


@pytest.mark.parametrize(("left", "verdict"), [({"beat_at": PAST}, "stale"), ({"state": "stopping"}, "stopped")])
def test_a_row_long_lapsed_or_stopped_is_taken_over_and_says_whose_it_was(conn, left, verdict):
    store_phases.register(conn, "devbox", ["docker"], 2, "up", "1.0", {}, machine_id="laptop")
    _workers_set(conn, "devbox", **left)
    taken = store_phases.register(conn, "devbox", ["os:macos"], 1, "up", "2.0", {}, machine_id="desk")
    assert (taken.verdict, taken.ok) == (verdict, True)
    assert taken.prior is not None and taken.prior["machine_id"] == "laptop"
    (row,) = store_phases.list_workers(conn)
    assert (row["machine_id"], row["capabilities_json"], row["state"]) == ("desk", ["os:macos"], "up")


def test_a_live_row_with_no_machine_recorded_counts_as_another_machine_s(conn):
    """A row an older build wrote has machine_id '' (0023's default): it may be a live worker elsewhere."""
    store_phases.register(conn, "devbox", [], 1, "up", "1.0", {}, machine_id="laptop")
    _workers_set(conn, "devbox", machine_id="")
    assert store_phases.register(conn, "devbox", [], 1, "up", "2.0", {}, machine_id="laptop").verdict == "refused"


def test_a_row_an_older_build_left_up_is_never_taken_over_however_old_its_beat(conn):
    """An older build writes beat_at only when it registers, so an hours-old beat on a '' row may be a live worker."""
    store_phases.register(conn, "devbox", [], 1, "up", "1.0", {}, machine_id="laptop")
    _workers_set(conn, "devbox", machine_id="", beat_at=PAST, doctor_at=PAST, started_at=PAST)
    assert store_phases.register(conn, "devbox", [], 1, "up", "2.0", {}, machine_id="desk").verdict == "refused"
    _workers_set(conn, "devbox", state="stopping")  # its own clean stop
    assert store_phases.register(conn, "devbox", [], 1, "up", "2.0", {}, machine_id="desk").verdict == "stopped"


def test_two_machines_registering_one_new_name_at_once_give_one_winner(store_url, tmp_path):
    url = f"sqlite:///{tmp_path / 'store.db'}" if store_url.startswith("sqlite") else store_url
    open_store(url, AT).close()  # migrated once, before the race
    gate = threading.Barrier(2)
    results: dict[str, store_phases.Registration] = {}

    def register(machine: str) -> None:
        c = open_store(url, AT)
        try:
            gate.wait(timeout=10)
            results[machine] = store_phases.register(c, "devbox", [], 1, "up", "1.0", {}, machine_id=machine)
        finally:
            c.close()

    threads = [threading.Thread(target=register, args=(m,)) for m in ("laptop", "desk")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(r.verdict for r in results.values()) == ["new", "refused"], results
    (winner,) = [m for m, r in results.items() if r.ok]
    (loser,) = [r for r in results.values() if not r.ok]
    assert loser.prior is not None and loser.prior["machine_id"] == winner
    c = open_store(url, AT)
    try:
        (row,) = store_phases.list_workers(c)
        assert row["machine_id"] == winner
    finally:
        c.close()


def test_forget_marks_a_dead_older_build_row_stopping_and_the_next_start_takes_it_over(conn):
    assert store_phases.forget_worker(conn, "devbox").verdict == "absent"
    store_phases.register(conn, "devbox", [], 1, "up", "1.0", {}, machine_id="laptop")
    assert store_phases.forget_worker(conn, "devbox").verdict == "live", "a recently beaten machine's row"
    assert store_phases.list_workers(conn)[0]["state"] == "up"
    _workers_set(conn, "devbox", machine_id="", beat_at=PAST)  # what a crashed older build leaves
    assert store_phases.register(conn, "devbox", [], 1, "up", "2.0", {}, machine_id="desk").verdict == "refused"
    done = store_phases.forget_worker(conn, "devbox")
    assert done.verdict == "forget" and done.prior is not None and done.prior["state"] == "up"
    assert store_phases.list_workers(conn)[0]["state"] == "stopping"
    assert store_phases.forget_worker(conn, "devbox").verdict == "already", "a repeat changes nothing"
    assert store_phases.register(conn, "devbox", [], 1, "up", "2.0", {}, machine_id="desk").verdict == "stopped"


def test_forget_with_force_frees_even_a_recently_beaten_row(conn):
    store_phases.register(conn, "devbox", [], 1, "up", "1.0", {}, machine_id="laptop")
    assert store_phases.forget_worker(conn, "devbox", force=True).verdict == "forget"
    assert store_phases.list_workers(conn)[0]["state"] == "stopping"


def test_a_worker_beats_only_its_own_machine_s_row(conn):
    assert store_phases.beat_worker(conn, "devbox", "laptop") is False, "no row yet"
    store_phases.register(conn, "devbox", [], 1, "up", "1.0", {}, machine_id="laptop")
    _workers_set(conn, "devbox", beat_at=PAST)
    assert store_phases.beat_worker(conn, "devbox", "laptop") is True
    (row,) = store_phases.list_workers(conn)
    assert row["beat_at"] > PAST
    _workers_set(conn, "devbox", beat_at=PAST)
    store_phases.register(conn, "devbox", [], 1, "up", "1.0", {}, machine_id="desk")  # the stale row, taken over
    assert store_phases.beat_worker(conn, "devbox", "laptop") is False, "the old machine learns its row is gone"


def test_a_refused_launch_s_release_gives_the_attempt_back(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.release(conn, claim, "w1", "the launch was refused", 0, refund=True)
    assert store_phases.get_row(conn, "ship", "p1")["attempts"] == 0
    assert store_phases.claim_next(conn, "w1", [], 1).epoch == 2


def test_a_phase_out_of_attempts_is_never_claimed_and_the_chair_finishes_it_failed(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    for epoch in (1, 2, 3):
        claim = store_phases.claim_next(conn, f"w{epoch}", [], 1)
        assert claim is not None and claim.epoch == epoch
        _set(conn, "p1", lease_until=PAST)  # each holder lost its lease without a verdict
    assert store_phases.claim_next(conn, "w4", [], 1) is None
    assert store_phases.apply_changes(conn, [_change(op="exhaust", reason="3 claims")], "chair-loop") == 1
    assert store_phases.apply_changes(conn, [_change(op="exhaust", reason="3 claims")], "chair-loop") == 0
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["outcome"], row["attempts"]) == ("finished", "failed", 3)


def test_an_exhaust_never_takes_a_claim_its_holder_still_has(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    store_phases.claim_next(conn, "w1", [], 1)
    _set(conn, "p1", attempts=3)
    assert store_phases.apply_changes(conn, [_change(op="exhaust", reason="x")], "chair-loop") == 0
    assert store_phases.get_row(conn, "ship", "p1")["state"] == "claimed"


def test_a_withdrawn_phase_is_not_claimed_and_comes_back_on_reopen(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    assert store_phases.apply_changes(conn, [_change(op="withdraw", reason="its initiative is held")], "chair-loop") == 1
    assert store_phases.get_row(conn, "ship", "p1")["state"] == "cancelled"
    assert store_phases.claim_next(conn, "w1", [], 1) is None
    assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=0)], "chair-loop") == 1
    assert store_phases.claim_next(conn, "w1", [], 1) is not None
    assert store_phases.apply_changes(conn, [_change(op="withdraw", reason="held")], "chair-loop") == 0  # claimed now


def test_phases_no_one_here_can_meet_never_stand_in_front_of_one_it_can(conn):
    """Forty macOS phases ahead of one any worker can run: a Linux worker pages past them to it."""
    blocked = [_change(f"mac{n:02d}", seq=n, requires=["os:macos"]) for n in range(40)]
    store_phases.apply_changes(conn, [*blocked, _change("any", seq=99)], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", ["os:linux"], 1)
    assert claim is not None and claim.phase == "any"


@pytest.mark.parametrize("store_url", ["postgres"], indirect=True)
def test_a_claimer_skips_a_row_another_holds_locked_instead_of_waiting(store_url):
    """One transaction holds the first phase locked; a claim taken meanwhile gets the second, at once."""
    setup = open_store(store_url, AT)
    store_phases.apply_changes(setup, [_change("p0", seq=0), _change("p1", seq=1)], "chair-loop")
    holder = open_store(store_url, AT)
    other = open_store(store_url, AT)
    try:
        with holder.transaction():
            holder.query_one("SELECT phase FROM phase_queue WHERE phase = 'p0' FOR UPDATE")
            claim = store_phases.claim_next(other, "w2", [], 1)
            assert claim is not None and claim.phase == "p1"
    finally:
        holder.close()
        other.close()
        setup.close()


@pytest.mark.parametrize("store_url", ["postgres"], indirect=True)
def test_two_workers_claiming_at_once_never_take_the_same_phase(store_url):
    """Two connections, eight phases, each claiming until no ready row is left: every phase is taken exactly once
    (Postgres only, where the claims run concurrently; sqlite's in-memory store is one connection). A claim that finds
    nothing while rows are left (the other holds the last one locked) just tries again, as a worker's poll does."""
    setup = open_store(store_url, AT)
    store_phases.apply_changes(setup, [_change(f"p{n}", seq=n) for n in range(8)], "chair-loop")
    taken: dict[str, list[str]] = {"w1": [], "w2": []}
    start = threading.Barrier(2)

    def claim_all(name: str) -> None:
        own = open_store(store_url, AT)
        start.wait()
        for _ in range(200):
            found = store_phases.claim_next(own, name, [], 8)
            if found is not None:
                taken[name].append(found.phase)
            elif not [r for r in store_phases.list_rows(own) if r["state"] == "ready"]:
                break
        own.close()

    threads = [threading.Thread(target=claim_all, args=(name,)) for name in taken]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    every = taken["w1"] + taken["w2"]
    assert sorted(every) == [f"p{n}" for n in range(8)]
    assert {r["claim_epoch"] for r in store_phases.list_rows(setup)} == {1}
    setup.close()


def _step(task, kind, sha="", run="ship.p1-1", epoch=1):
    from harness.store_steps import step_key, step_row

    return step_row(run_id=run, step=step_key("task", task, kind, 0), initiative="ship", phase="p1", task_id=task,
                    kind=kind, round_=0, ok=True, verdict="", result={}, finished_at="", started_at="",
                    subject_sha=sha, worker="w1", claim_epoch=epoch)


def test_a_lane_writes_its_step_rows_only_while_its_worker_holds_the_claim(conn):
    from harness.store_steps import steps_for

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.held(conn, "ship", "p1", "w1", claim.epoch)
    assert store_phases.put_steps_fenced(conn, [_step("t1", "rollup", "a1")], "w1", claim.epoch)
    assert store_phases.put_steps_fenced(conn, [_step("t1", "rollup", "a1")], "w1", claim.epoch)  # a repeat: no change
    (row,) = steps_for(conn, "ship.p1-1")
    assert row["finished_at"].endswith("Z") and row["started_at"] == row["finished_at"] and row["subject_sha"] == "a1"
    assert not store_phases.put_steps_fenced(conn, [_step("t2", "rollup")], "w2", claim.epoch)  # not its claim
    assert not store_phases.put_steps_fenced(conn, [_step("t2", "rollup")], "w1", claim.epoch + 1)
    _set(conn, "p1", lease_until=PAST)  # the store's clock moved past the lease
    assert not store_phases.held(conn, "ship", "p1", "w1", claim.epoch)
    assert not store_phases.put_steps_fenced(conn, [_step("t2", "rollup")], "w1", claim.epoch)
    assert [r["step"] for r in steps_for(conn, "ship.p1-1")] == ["task/t1/rollup"]


def test_a_lane_stops_holding_its_claim_once_the_lease_is_inside_the_margin(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.held(conn, "ship", "p1", "w1", claim.epoch, margin_s=15)
    assert not store_phases.held(conn, "ship", "p1", "w1", claim.epoch, margin_s=3600)


def test_a_shorter_lease_is_the_claim_s_own_and_its_lane_reads_its_margin_from_the_row(conn):
    from harness import phase_pick

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1, lease_s=48)
    row = store_phases.get_row(conn, "ship", "p1")
    assert phase_pick.seconds(row["heartbeat_at"], row["lease_until"]) == 48 and claim.lease_until == row["lease_until"]
    assert phase_pick.margin_of(row) == 12
    renewed = store_phases.heartbeat(conn, claim, "w1", lease_s=48)
    row = store_phases.get_row(conn, "ship", "p1")
    assert renewed == row["lease_until"] and phase_pick.seconds(row["heartbeat_at"], row["lease_until"]) == 48
    assert store_phases.held(conn, "ship", "p1", "w1", claim.epoch, None)  # 48 s left, more than its 12 s margin
    assert not store_phases.held(conn, "ship", "p1", "w1", claim.epoch, 50)  # a margin past the lease: not held


def test_the_chair_marks_a_lapsed_claim_lost_once_and_never_a_claim_a_worker_holds(conn):
    from harness import phase_pick

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.set_run(conn, claim, "w1", "ship.p1-1")
    held_row = store_phases.get_row(conn, "ship", "p1")
    mark = _change(op="mark_lost", epoch=claim.epoch, reason=phase_pick.lost_reason(held_row))
    assert store_phases.apply_changes(conn, [mark], "chair-loop") == 0  # its lease has not lapsed: the worker's
    _set(conn, "p1", lease_until=PAST)
    lapsed = store_phases.get_row(conn, "ship", "p1")
    mark = _change(op="mark_lost", epoch=claim.epoch, reason=phase_pick.lost_reason(lapsed))
    assert store_phases.apply_changes(conn, [_change(op="mark_lost", epoch=claim.epoch + 1, reason="x")], "chair-loop") == 0
    assert store_phases.apply_changes(conn, [mark], "chair-loop") == 1
    assert store_phases.apply_changes(conn, [mark], "chair-loop") == 0  # a repeat changes nothing
    row = store_phases.get_row(conn, "ship", "p1")
    assert row["reason"] == f"run lost: w1's claim at epoch 1 lapsed at {PAST}, leaving run ship.p1-1; claimable again"
    assert (row["state"], row["claimed_by"], row["claim_epoch"], row["attempts"]) == ("claimed", "w1", 1, 1)
    second = store_phases.claim_next(conn, "w2", [], 1)  # the mark leaves it claimable
    assert second is not None and second.epoch == 2
    assert store_phases.get_row(conn, "ship", "p1")["reason"] == ""  # A's mark is not shown on B's live claim
    assert store_phases.apply_changes(conn, [mark], "chair-loop") == 0  # and never touches the new claim


def test_a_claim_clears_only_a_run_lost_mark_and_keeps_any_other_reason(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    _set(conn, "p1", reason="the last attempt failed: t1's check")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert claim is not None and store_phases.get_row(conn, "ship", "p1")["reason"] == "the last attempt failed: t1's check"


def test_the_lost_lane_refund_tag_rides_the_release_and_the_claim_and_the_chair_marks_it_told_once(conn):
    from harness import phase_pick

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    spent = phase_pick.with_refunds(f"{phase_pick.GAVE_UP} (silent); tasks left ready", phase_pick.LOST_REFUNDS)
    assert store_phases.release(conn, claim, "w1", spent, 0, refund=True)
    told = phase_pick.with_refunds(spent, phase_pick.LOST_REFUNDS, told=True)
    tell = _change(op="tell_gave_up", seen=spent, reason=told)
    assert store_phases.apply_changes(conn, [_change(op="tell_gave_up", seen="other", reason=told)], "chair") == 0
    assert store_phases.apply_changes(conn, [tell], "chair-loop") == 1
    assert store_phases.apply_changes(conn, [tell], "chair-loop") == 0  # told once
    again = store_phases.claim_next(conn, "w1", [], 1)  # the next claim reads the episode's count, told
    assert again is not None and phase_pick.refunds_of(str(again.row["reason"])) == (phase_pick.LOST_REFUNDS, True)
    assert store_phases.apply_changes(conn, [_change(op="tell_gave_up", seen=told, reason=told)], "chair") == 0
    assert store_phases.finish(conn, again, "w1", "failed", "out of attempts")
    reopen = _change(op="reopen", epoch=again.epoch, reason="work came back")
    assert store_phases.apply_changes(conn, [reopen], "chair-loop") == 1  # a new episode: its count starts at 0
    assert phase_pick.refunds_of(store_phases.get_row(conn, "ship", "p1")["reason"]) == (0, False)


def test_the_rollups_and_the_last_review_round_of_a_phase_are_read_back(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.put_steps_fenced(conn, [_step("t1", "rollup", "a1"), _step("t1", "checks")], "w1", claim.epoch)
    rows = store_phases.rollup_rows(conn, ["ship"])
    assert [(r["phase"], r["task_id"], r["subject_sha"]) for r in rows] == [("p1", "t1", "a1")]
    assert store_phases.rollup_rows(conn, ["other"]) == [] and store_phases.rollup_rows(conn, []) == []
    assert store_phases.last_round(conn, "ship", "p1") is None
    p = conn.dialect.placeholder
    for number, verdict in ((1, "revise"), (2, "approve")):
        conn.execute(
            f"INSERT INTO review_rounds VALUES ({', '.join([p] * 13)})",
            ("ship", "p1", number, "h", verdict, "", "{}", "", "r", "w1", 1, 0.0, AT),
        )
    assert store_phases.last_round(conn, "ship", "p1") == (2, "approve")


def _smoke(round_, ok, sha, run="ship.p1-1", reason="", worker="w1"):
    from harness.store_steps import step_key, step_row

    return step_row(run_id=run, step=step_key("phase", "", "smoke", round_), initiative="ship", phase="p1", task_id="",
                    kind="smoke", round_=round_, ok=ok, verdict="passed" if ok else "failed",
                    result={"tip": sha, "cmds": ["smoke"], "reason": reason}, finished_at="", subject_sha=sha,
                    worker=worker, claim_epoch=1)


def test_the_smokes_a_host_passed_are_read_back_whatever_the_phase_and_no_other_host_or_failure(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    rows = [_smoke(1, True, "a1", run="ship.p1-1"), _smoke(1, False, "a2", run="ship.p1-2"),
            _smoke(1, True, "a3", run="ship.p1-3", worker="w2"), _smoke(2, True, "a4", run="ship.p1-4")]
    assert store_phases.put_steps_fenced(conn, rows, "w1", claim.epoch)
    host = store_phases.recent_smoke_rows(conn, 50, "w1")
    assert [(r["run_id"], r["worker"]) for r in host] == [("ship.p1-4", "w1"), ("ship.p1-1", "w1")]
    assert [r["run_id"] for r in store_phases.recent_smoke_rows(conn, 1, "w1")] == ["ship.p1-4"]
    assert store_phases.recent_smoke_rows(conn, 50, "nobody") == []


def test_the_phase_smoke_rows_are_read_back_decoded_for_every_run_or_one(conn):
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.put_steps_fenced(conn, [_smoke(1, False, "a1", reason="the phase smoke failed: x")], "w1", claim.epoch)
    assert store_phases.put_steps_fenced(conn, [_smoke(1, True, "a1", run="ship.p1-2"), _step("t1", "rollup", "a1")],
                                         "w1", claim.epoch)
    rows = store_phases.smoke_rows(conn, "ship", "p1")
    assert {(r["run_id"], r["round"], r["ok"], r["verdict"], r["subject_sha"]) for r in rows} == {
        ("ship.p1-1", 1, 0, "failed", "a1"), ("ship.p1-2", 1, 1, "passed", "a1")}
    assert {r["worker"] for r in rows} == {"w1"}  # the host each ran on, which reuse is keyed on
    mine = store_phases.smoke_rows(conn, "ship", "p1", "ship.p1-1")
    assert [r["result_json"] for r in mine] == [{"tip": "a1", "cmds": ["smoke"], "reason": "the phase smoke failed: x"}]
    assert store_phases.smoke_rows(conn, "ship", "p2") == []


def _build(task, ok, run, error=""):
    from harness.store_steps import step_key, step_row

    return step_row(run_id=run, step=step_key("task", task, "build", 0), initiative="ship", phase="p1", task_id=task,
                    kind="build", round_=0, ok=ok, verdict="passed" if ok else "failed",
                    result={"files_touched": [], **({"error": error} if error else {})}, finished_at="", worker="w1",
                    claim_epoch=1)


def test_a_not_rolled_up_reason_quotes_only_each_task_s_latest_build_failure(conn):
    from harness import phase_pick

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert store_phases.put_steps_fenced(conn, [_build("t1", False, "ship.p1-1", "t1: old: the first build failed"),
                                                _build("t2", False, "ship.p1-1", "t2: patch_empty: nothing touched"),
                                                _build("t3", True, "ship.p1-1")], "w1", claim.epoch)
    assert store_phases.put_steps_fenced(conn, [_build("t1", True, "ship.p1-2"),
                                                _build("t3", False, "ship.p1-2", "t3: patch_empty: nothing touched")],
                                         "w1", claim.epoch)

    failures = phase_pick.task_failures(store_phases.build_failure_rows(conn, "ship", "p1"))

    assert failures == {"t2": "t2: patch_empty: nothing touched", "t3": "t3: patch_empty: nothing touched"}
    reason = phase_pick.lane_verdict(["t1", "t2", "t3"], [], None, 1, smoke=None, failures=failures).reason
    assert "old: the first build failed" not in reason
    assert "t1, t2 (patch_empty: nothing touched), t3 (patch_empty: nothing touched)" in reason
    assert store_phases.build_failure_rows(conn, "ship", "p2") == []


def test_a_machine_with_no_thread_budget_reads_zero(conn):
    assert store_phases.host_threads(conn, "nobody") == 0


def _task_row(conn, task, state="ready"):
    from harness.store_queue import upsert

    upsert(conn, {"initiative": "ship", "task_id": task, "kind": "task", "phase": "p1", "state": state, "needs": [],
                  "title": task, "surfaces": {}, "body": "", "extra": {}, "updated_at": AT, "updated_by": "t"})


def test_the_tasks_commits_are_read_for_the_chair(conn):
    for task in ("t1", "t2"):
        _task_row(conn, task)
    assert [(r["task_id"], r["state"], r["merged_commit"]) for r in store_phases.task_commits(conn, ["ship"])] == [
        ("t1", "ready", ""), ("t2", "ready", "")]


def test_a_task_is_approved_with_its_commit_in_one_transaction_or_not_at_all(conn):
    from harness import store_api

    _task_row(conn, "t1")
    _task_row(conn, "t2", state="done")
    assert store_api.approve_on(conn, "ship", "t1", "a1", "chair-loop", AT) == store_api.MergeRecorded(1)
    assert store_api.approve_on(conn, "ship", "t1", "a1", "chair-loop", AT) == store_api.MergeRecorded(0)  # a repeat
    assert isinstance(store_api.approve_on(conn, "ship", "nope", "b2", "chair-loop", AT), store_api.StateRefused)
    rows = {r["task_id"]: (r["state"], r["merged_commit"]) for r in store_phases.task_commits(conn, ["ship"])}
    assert rows["t1"] == ("approved", "a1")


def _review_round(number, verdict, reason="", revision=None):
    from harness.store_steps import round_row

    return round_row(initiative="ship", phase="p1", round_=number, verdict=verdict, reason=reason, head_sha="h1",
                     revision=revision, evidence_step=f"phase/review/{number}", run_id="ship.p1-1", worker="w1",
                     claim_epoch=1, cost_usd=0.25)


def test_a_round_is_written_with_its_review_step_only_under_the_claim_and_once(conn):
    from harness.store_steps import steps_for

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    review = {**_step("t1", "rollup"), "step": "phase/review/1", "kind": "review", "task_id": "", "round": 1}
    revision = {"id": "p1-rev-1", "kind": "revision"}
    assert not store_phases.put_steps_fenced(conn, [review], "w2", claim.epoch, rounds=[_review_round(1, "revise")])
    assert store_phases.review_rounds(conn, "ship", "p1") == []  # refused: neither the step nor the round
    assert store_phases.put_steps_fenced(conn, [review], "w1", claim.epoch,
                                         rounds=[_review_round(1, "revise", "dup", revision)])
    assert not store_phases.put_steps_fenced(conn, [], "w1", claim.epoch + 1, rounds=[_review_round(2, "approve")])
    assert store_phases.put_steps_fenced(conn, [], "w1", claim.epoch, rounds=[_review_round(1, "approve")])  # a repeat
    (row,) = store_phases.review_rounds(conn, "ship", "p1")
    assert {k: row[k] for k in ("round", "verdict", "reason", "head_sha", "revision_json", "cost_usd", "run_id")} == {
        "round": 1, "verdict": "revise", "reason": "dup", "head_sha": "h1", "revision_json": revision,
        "cost_usd": 0.25, "run_id": "ship.p1-1"}  # the first write's round stands
    assert [s["step"] for s in steps_for(conn, "ship.p1-1")] == ["phase/review/1"]


def test_phase_rounds_lists_every_phase_s_rounds_and_leaves_out_the_initiative_review_s_own(conn):
    from harness.store_steps import round_row

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    own = round_row(initiative="ship", phase="", round_=1, verdict="approve", reason="whole", head_sha="h1",
                    run_id="ship.init-1", worker="w1", claim_epoch=1)
    store_phases.put_steps_fenced(conn, [], "w1", claim.epoch,
                                  rounds=[_review_round(1, "revise", "again"), _review_round(2, "approve", "fat"), own])
    assert store_phases.phase_rounds(conn, "ship") == [
        {"phase": "p1", "round": 1, "verdict": "revise", "reason": "again"},
        {"phase": "p1", "round": 2, "verdict": "approve", "reason": "fat"},
    ]


def test_a_reopen_ends_the_review_episode_once_and_a_withdrawn_phase_with_no_round_gets_none(conn):
    store_phases.apply_changes(conn, [_change(), _change("p2", seq=1)], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.put_steps_fenced(conn, [], "w1", claim.epoch, rounds=[_review_round(1, "revise"), _review_round(2, "approve")])
    store_phases.finish(conn, claim, "w1", "approved", "the phase review approved it in round 2")
    assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=claim.epoch, reason="ready again")], "chair-loop") == 1
    assert [(r["round"], r["verdict"], r["reason"]) for r in store_phases.review_rounds(conn, "ship", "p1")] == [
        (1, "revise", ""), (2, "approve", ""), (3, "reopened", "ready again")]
    assert store_phases.last_round(conn, "ship", "p1") == (3, "reopened")
    assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=claim.epoch)], "chair-loop") == 0
    assert len(store_phases.review_rounds(conn, "ship", "p1")) == 3  # a repeat writes no second boundary
    store_phases.apply_changes(conn, [_change("p2", op="withdraw", reason="held")], "chair-loop")
    assert store_phases.apply_changes(conn, [_change("p2", op="reopen", epoch=0)], "chair-loop") == 1
    assert store_phases.review_rounds(conn, "ship", "p2") == []


def test_releasing_a_hold_keeps_the_review_episode_and_its_round_cap(conn):
    """A withdraw is a hold (the hard stop on spend flaps it on its own): reopening from `cancelled` writes no
    boundary, so the rounds the phase already spent still count. Only a reopen from `finished` starts an episode."""
    from harness import review_loop

    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.put_steps_fenced(conn, [], "w1", claim.epoch, rounds=[_review_round(1, "revise"), _review_round(2, "revise")])
    store_phases.release(conn, claim, "w1", "the account's limit stopped the lane", 0)
    for _ in range(3):  # the limit flaps: withdrawn, then reopened, three times
        assert store_phases.apply_changes(conn, [_change(op="withdraw", reason="the hard stop on spend")], "chair-loop") == 1
        assert store_phases.apply_changes(conn, [_change(op="reopen", epoch=claim.epoch, reason="ready again")],
                                          "chair-loop") == 1
    rounds = store_phases.review_rounds(conn, "ship", "p1")
    assert [(r["round"], r["verdict"]) for r in rounds] == [(1, "revise"), (2, "revise")]
    assert store_phases.last_round(conn, "ship", "p1") == (2, "revise")
    assert len(review_loop.episode(review_loop.rounds_of(rounds))) == 2


def test_a_phase_an_older_worker_parked_built_is_queued_again_at_the_cost_of_an_attempt(conn):
    """(b) of L1's review: the requeue no longer gives the phase its attempts back; it counts one, since the park gave
    its claim's back."""
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    _set(conn, "p1", state="built", lease_until="", attempts=1)
    review = {"op": "review", "initiative": "ship", "phase": "p1", "epoch": claim.epoch, "reason": "parked by L1"}
    assert store_phases.apply_changes(conn, [{**review, "epoch": claim.epoch + 1}], "chair-loop") == 0
    assert store_phases.apply_changes(conn, [review], "chair-loop") == 1
    assert store_phases.apply_changes(conn, [review], "chair-loop") == 0
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["attempts"]) == ("ready", 2)


def test_a_review_that_carries_a_place_moves_the_row_there_and_one_without_keeps_its_own(conn):
    """C5's order pass places a `built` row as its review makes it ready, so it never keeps an old seq that a new row
    numbered from 0 also takes. A review with no place (an older chair's) leaves band and seq as they were."""
    store_phases.apply_changes(conn, [_change(band=1, seq=7)], "chair-loop")
    claim = store_phases.claim_next(conn, "w1", [], 1)
    _set(conn, "p1", state="built", lease_until="", attempts=1)
    review = {"op": "review", "initiative": "ship", "phase": "p1", "epoch": claim.epoch, "reason": "parked by L1"}
    assert store_phases.apply_changes(conn, [{**review, "band": 0, "seq": 3}], "chair-loop") == 1
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["band"], row["seq"]) == ("ready", 0, 3)
    _set(conn, "p1", state="built", lease_until="")
    assert store_phases.apply_changes(conn, [review], "chair-loop") == 1
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["band"], row["seq"]) == ("ready", 0, 3)


def _sha(conn):
    return store_phases.get_row(conn, "ship", "p1")["cartridge_sha"]


def test_a_reopen_a_review_and_a_rereview_restamp_the_sha_and_one_without_keeps_the_rows(conn):
    """A phase queued again builds with the snapshot published for that queue; a write carrying none leaves its own."""
    store_phases.apply_changes(conn, [_change(cartridge_sha="sha-a")], "chair-loop")
    assert _sha(conn) == "sha-a"
    claim = store_phases.claim_next(conn, "w1", [], 1)
    again = {"initiative": "ship", "phase": "p1", "epoch": claim.epoch, "reason": "again"}
    for state, outcome, op in (("finished", "failed", "reopen"), ("built", "", "review"), ("finished", "revised", "rereview")):
        _set(conn, "p1", state=state, outcome=outcome, lease_until="", cartridge_sha="sha-a")
        assert store_phases.apply_changes(conn, [{**again, "op": op}], "chair-loop") == 1
        assert _sha(conn) == "sha-a", f"a {op} with no sha keeps the row's"
        _set(conn, "p1", state=state, outcome=outcome, lease_until="")
        assert store_phases.apply_changes(conn, [{**again, "op": op, "cartridge_sha": "sha-b"}], "chair-loop") == 1
        assert _sha(conn) == "sha-b", f"a {op} carrying one restamps the row"


def test_the_operator_reopen_stamps_the_latest_published_sha_it_is_given(conn):
    store_phases.apply_changes(conn, [_change(cartridge_sha="sha-a")], "chair-loop")
    _set(conn, "p1", state="finished", outcome="failed", attempts=3, lease_until="")
    done = store_phases.reopen_phase(conn, "ship", "p1", "op", "again", cartridge_sha="sha-b")
    assert done.verdict == "reopen" and _sha(conn) == "sha-b"


def _old_park(conn, claim):
    """An L1 worker's park, as it shipped: `built`, the claim's attempt given back."""
    p = conn.dialect.placeholder
    conn.execute(f"UPDATE phase_queue SET state = 'built', lease_until = '', attempts = attempts - 1 "
                 f"WHERE initiative = {p} AND phase = {p} AND claim_epoch = {p}", ("ship", claim.phase, claim.epoch))


def test_an_old_worker_that_keeps_parking_a_phase_runs_it_out_of_attempts_instead_of_looping(conn):
    """Rollout: an L1 worker claims and parks, the new chair requeues, again and again. Each requeue costs an attempt
    the park does not give back, so the row stops being claimable and the chair's `exhaust` finishes it failed."""
    store_phases.apply_changes(conn, [_change()], "chair-loop")
    from harness import phase_pick

    claims = 0
    while (claim := store_phases.claim_next(conn, "old", [], 1)) is not None:
        claims += 1
        assert claims <= phase_pick.MAX_ATTEMPTS, "the claim, park and requeue loop did not end"
        _old_park(conn, claim)
        review = {"op": "review", "initiative": "ship", "phase": "p1", "epoch": claim.epoch, "reason": "parked by L1"}
        assert store_phases.apply_changes(conn, [review], "chair-loop") == 1
    row = store_phases.get_row(conn, "ship", "p1")
    assert (row["state"], row["attempts"]) == ("ready", phase_pick.MAX_ATTEMPTS)
    exhaust = {"op": "exhaust", "initiative": "ship", "phase": "p1", "reason": "out of attempts"}
    assert store_phases.apply_changes(conn, [exhaust], "chair-loop") == 1
    assert store_phases.get_row(conn, "ship", "p1")["outcome"] == "failed"


def test_the_chair_quarantines_a_quarantined_phase_s_task_with_its_mark_in_the_same_write_as_the_queue(conn):
    from harness import store_api

    _task_row(conn, "t1")
    _task_row(conn, "t2", state="in_progress")
    store_api.queue_upsert_on(conn, {"initiative": "ship", "task_id": "t1", "extra": {"kept": 1}})
    mark = {"cause": "review", "reason": "goal missed", "run": "ship.p1-4"}

    def quarantine(task, state):
        return {"op": "quarantine_task", "initiative": "ship", "phase": "p1", "task_id": task, "from": state,
                "mark_key": "quarantine_mark", "mark": mark}

    changes = [_change(), quarantine("t1", "ready"), quarantine("t2", "ready")]  # t2 moved on: not quarantined
    assert store_api.phase_changes_on(conn, changes, "chair-loop") == 2
    rows = {r["task_id"]: r for r in store_api.queue_rows_on(conn, "ship", "task")}
    assert (rows["t1"]["state"], rows["t1"]["extra"]) == ("quarantined", {"kept": 1, "quarantine_mark": mark})
    assert (rows["t2"]["state"], rows["t2"]["extra"]) == ("in_progress", {})
    assert store_phases.get_row(conn, "ship", "p1")["state"] == "ready"
    assert store_api.phase_changes_on(conn, changes, "chair-loop") == 0  # a repeat changes nothing


def _failed_after_three_claims(conn):
    """A phase whose three claims ended without a verdict and whose last finished it failed, after one review round."""
    store_phases.apply_changes(conn, [_change(requires=["docker"], seq=2000)], "chair-loop")
    for epoch in (1, 2, 3):
        claim = store_phases.claim_next(conn, "w1", ["docker"], 1)
        if epoch == 1:
            store_phases.put_steps_fenced(conn, [], "w1", claim.epoch, rounds=[_review_round(1, "revise")])
        if epoch < 3:
            store_phases.release(conn, claim, "w1", "tasks left ready", 0)
    store_phases.finish(conn, claim, "w1", "failed", "the phase smoke failed")


def test_reopen_puts_a_failed_phase_back_to_ready_records_who_and_why_and_starts_a_new_episode(conn):
    _failed_after_three_claims(conn)
    done = store_phases.reopen_phase(conn, "ship", "p1", "pat", "the flaky check is fixed")
    assert (done.verdict, done.prior["outcome"], done.prior["attempts"]) == ("reopen", "failed", 3)
    row = store_phases.get_row(conn, "ship", "p1")
    assert done.after == row
    assert ({k: row[k] for k in ("state", "outcome", "attempts", "claim_epoch", "reason", "updated_by")} ==
            {"state": "ready", "outcome": "", "attempts": 0, "claim_epoch": 3,
             "reason": "reopened by pat: the flaky check is fixed", "updated_by": "pat"})
    assert (row["requires_json"], row["band"], row["seq"]) == (["docker"], 1, 2000)  # its requirements and place kept
    rounds = store_phases.review_rounds(conn, "ship", "p1")
    assert [(r["round"], r["verdict"], r["reason"]) for r in rounds] == [
        (1, "revise", ""), (2, "reopened", "reopened by pat: the flaky check is fixed")]
    again = store_phases.claim_next(conn, "w2", ["docker"], 1)  # claimable at once, a fresh episode of attempts
    assert again is not None and (again.epoch, again.row["attempts"]) == (4, 1)


def test_reopen_again_on_the_ready_row_changes_nothing(conn):
    _failed_after_three_claims(conn)
    store_phases.reopen_phase(conn, "ship", "p1", "pat", "fixed")
    before = store_phases.get_row(conn, "ship", "p1")
    done = store_phases.reopen_phase(conn, "ship", "p1", "sam", "again")
    assert (done.verdict, done.after) == ("already", before)
    assert store_phases.get_row(conn, "ship", "p1") == before
    assert len(store_phases.review_rounds(conn, "ship", "p1")) == 2  # no second boundary


def test_reopen_leaves_a_quarantined_phase_to_triage_and_a_failed_one_with_no_round_writes_no_boundary(conn):
    store_phases.apply_changes(conn, [_change(), _change("p2", seq=1)], "chair-loop")
    first = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.finish(conn, first, "w1", "quarantined", "goal missed")
    second = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.finish(conn, second, "w1", "failed", "the phase smoke failed")
    quarantined = store_phases.get_row(conn, "ship", "p1")
    assert store_phases.reopen_phase(conn, "ship", "p1", "pat", "triaged").verdict == "quarantined"
    assert store_phases.get_row(conn, "ship", "p1") == quarantined  # triage owns it: nothing written
    assert store_phases.reopen_phase(conn, "ship", "p2", "pat", "fixed").verdict == "reopen"
    assert store_phases.get_row(conn, "ship", "p2")["state"] == "ready"
    assert store_phases.review_rounds(conn, "ship", "p2") == []


def test_reopen_refuses_a_claimed_an_approved_and_an_unqueued_phase_and_a_dry_run_writes_nothing(conn):
    store_phases.apply_changes(conn, [_change(), _change("p2", seq=1), _change("p3", seq=2)], "chair-loop")
    approved = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.finish(conn, approved, "w1", "approved", "the phase review approved it in round 1")
    failed = store_phases.claim_next(conn, "w1", [], 1)
    store_phases.finish(conn, failed, "w1", "failed", "the phase smoke failed")
    store_phases.claim_next(conn, "w1", [], 1)  # p3, held
    before = {p: store_phases.get_row(conn, "ship", p) for p in ("p1", "p2", "p3")}
    assert store_phases.reopen_phase(conn, "ship", "p1", "pat", "x").verdict == "approved"
    assert store_phases.reopen_phase(conn, "ship", "p3", "pat", "x").verdict == "claimed"
    assert store_phases.reopen_phase(conn, "ship", "p9", "pat", "x").verdict == "absent"
    assert store_phases.reopen_phase(conn, "ship", "p2", "pat", "x", dry_run=True).verdict == "reopen"
    assert {p: store_phases.get_row(conn, "ship", p) for p in ("p1", "p2", "p3")} == before


def test_an_initiative_review_is_not_claimed_while_a_fix_row_is_open(conn):
    store_phases.apply_changes(conn, [_change("initiative", seq=5), _change("fix-1")], "chair-loop")
    first = store_phases.claim_next(conn, "w1", [], 1)
    assert first is not None and first.phase == "fix-1"
    assert store_phases.claim_next(conn, "w2", [], 1) is None  # the fix row is claimed: the review stays ready
    assert store_phases.get_row(conn, "ship", "initiative")["state"] == "ready"
    _set(conn, "fix-1", state="finished", outcome="approved", lease_until="")
    second = store_phases.claim_next(conn, "w2", [], 1)
    assert second is not None and second.phase == "initiative"


def test_reopening_an_initiative_review_beside_an_open_fix_row_leaves_it_waiting(conn):
    store_phases.apply_changes(conn, [_change("initiative", seq=5), _change("fix-1")], "chair-loop")
    _set(conn, "initiative", state="finished", outcome="quarantined")
    reopen = _change("initiative", op="reopen", seq=5, epoch=0, reason="the operator re-grounded the fix")
    assert store_phases.apply_changes(conn, [reopen], "chair-loop") == 1
    assert store_phases.get_row(conn, "ship", "initiative")["state"] == "waiting"
    _set(conn, "fix-1", state="finished", outcome="approved")
    release = {"op": "release", "initiative": "ship", "phase": "initiative", "reason": "the fix finished"}
    assert store_phases.apply_changes(conn, [release], "chair-loop") == 1
    assert store_phases.get_row(conn, "ship", "initiative")["state"] == "ready"


def _reopen_beside_fix_task(conn, task_state):
    store_phases.apply_changes(conn, [_change("initiative", seq=5)], "chair-loop")
    _set(conn, "initiative", state="finished", outcome="quarantined")
    upsert_work_item(conn, "ship", "t-fix", "fix-1", task_state, [], AT, "chair-loop")
    conn.execute(f"UPDATE work_items SET kind = 'task' WHERE task_id = {conn.dialect.placeholder}", ("t-fix",))
    reopen = _change("initiative", op="reopen", seq=5, epoch=0, reason="the operator re-grounded the fix")
    assert store_phases.apply_changes(conn, [reopen], "chair-loop") == 1
    return store_phases.get_row(conn, "ship", "initiative")["state"]


def test_reopening_an_initiative_review_beside_a_fix_task_with_no_queue_row_leaves_it_waiting(conn):
    assert _reopen_beside_fix_task(conn, "ready") == "waiting"


def test_reopening_an_initiative_review_beside_an_approved_fix_task_makes_it_ready(conn):
    assert _reopen_beside_fix_task(conn, "approved") == "ready"


def test_a_ready_initiative_review_is_not_claimed_beside_a_ready_fix_task_with_no_queue_row(conn):
    store_phases.apply_changes(conn, [_change("initiative", seq=5)], "chair-loop")
    upsert_work_item(conn, "ship", "t-fix", "fix-1", "ready", [], AT, "chair-loop")
    conn.execute(f"UPDATE work_items SET kind = 'task' WHERE task_id = {conn.dialect.placeholder}", ("t-fix",))
    assert store_phases.claim_next(conn, "w1", [], 1) is None
    assert store_phases.get_row(conn, "ship", "initiative")["state"] == "ready"
    conn.execute(f"UPDATE work_items SET state = 'approved' WHERE task_id = {conn.dialect.placeholder}", ("t-fix",))
    claim = store_phases.claim_next(conn, "w1", [], 1)
    assert claim is not None and claim.phase == "initiative"


def test_intake_titles_names_only_the_titles_a_filed_intake_row_carries(conn):
    p = conn.dialect.placeholder
    upsert_work_item(conn, "ship", "intake-1", "", "ready", [], AT, "chair-loop")
    conn.execute(f"UPDATE work_items SET kind = 'intake', title = {p} WHERE task_id = {p}",
                 ("Cleanup after phase p1 of ship", "intake-1"))
    upsert_work_item(conn, "ship", "t-other", "p1", "ready", [], AT, "chair-loop")
    both = ["Cleanup after phase p1 of ship", "Cleanup after phase p2 of ship"]
    assert store_phases.intake_titles(conn, both) == {"Cleanup after phase p1 of ship"}
    assert store_phases.intake_titles(conn, []) == set()
