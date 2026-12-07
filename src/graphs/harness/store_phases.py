"""The phase queue and the worker registry in the store: every read and write of `phase_queue` and `workers` (0020).

The chair writes a phase's row (`apply_changes`); a worker claims it (`claim_next`), keeps it (`heartbeat`), names its
run (`set_run`) and gives it back (`finish`, `release`). Every time is the store's own (`store_now`, read inside the
transaction that uses it), never a worker's clock. Every worker write is conditional on the claim it holds:
`claimed_by`, `claim_epoch`, state `claimed` and a lease not yet lapsed are in its WHERE clause, so a stale worker's
write matches no row (`phase_pick.fenced` is the same test, pure). Every write is safe to repeat: an insert is an
insert-ignore, an update names the state it moves from, and the registry row is an upsert of the worker's own row.

The rules (which row, how long, what a finished run means) are pure, in `harness.phase_pick`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness import initiative_review, phase_cost, phase_pick, phase_reopen, review_loop, worker_identity
from harness.store_dialect import Cell, Connection, Json, insert_ignore, json_load, json_text, upsert
from harness.store_steps import put_round, put_step, round_row
from harness.store_types import StepRow

__all__ = [
    "PHASE_COLUMNS",
    "WORKER_COLUMNS",
    "Claim",
    "Forgotten",
    "Registration",
    "Reopened",
    "apply_changes",
    "beat_worker",
    "claim_next",
    "finish",
    "finish_removed",
    "forget_worker",
    "get_row",
    "heartbeat",
    "held",
    "host_threads",
    "last_round",
    "lease_left",
    "list_rows",
    "list_workers",
    "live_claims",
    "phase_rounds",
    "plan_removal",
    "put_steps_fenced",
    "record_cartridges",
    "register",
    "release",
    "removal_plan",
    "reopen_phase",
    "review_rounds",
    "rollup_rows",
    "set_run",
    "smoke_rows",
    "store_now",
    "suite_rows",
    "task_attempt_rows",
    "task_commits",
]

PHASE_COLUMNS: tuple[str, ...] = (
    "initiative", "phase", "kind", "repo", "base_ref", "branch", "requires_json", "state", "outcome", "reason", "band",
    "seq", "budget_usd", "queued_at", "ready_at", "claimed_by", "claim_epoch", "run_id", "claimed_at", "heartbeat_at",
    "lease_until", "attempts", "updated_at", "updated_by", "cartridge_sha",
)
WORKER_COLUMNS: tuple[str, ...] = (
    "name", "capabilities_json", "lanes", "threads", "state", "version", "doctor_json", "doctor_at", "started_at", "beat_at",
    "machine_id", "cartridge_sha",
)
_JSON_COLUMNS = frozenset({"requires_json", "capabilities_json", "doctor_json"})
_MAX_PAGES = 64  # pages of candidates one claim reads before it gives up: 1024 claimable rows ahead of the first it meets

type Row = dict[str, object]
type Key = tuple[str, str]  # (initiative, phase)


@dataclass(frozen=True)
class Claim:
    """One claim a worker holds: the phase, the epoch every write of this claim carries, and the row as claimed."""

    initiative: str
    phase: str
    epoch: int
    lease_until: str
    row: Mapping[str, object]


def _decode(columns: Sequence[str], values: Sequence[Cell]) -> Row:
    return {c: json_load(v) if c in _JSON_COLUMNS else v for c, v in zip(columns, values, strict=True)}


def store_now(conn: Connection) -> str:
    """Edge. The store's clock as a stamp. Inside a transaction on Postgres this is the transaction's start time."""
    found = conn.query_one(conn.dialect.now_sql)
    if found is None or found[0] is None:
        raise RuntimeError("the store returned no current time")
    return phase_pick.stamp_of(str(found[0]))


def list_rows(conn: Connection) -> list[Row]:
    """Edge. Every queue row, in claim order. A `ready` row also carries `estimate` (`phase_cost.as_dict`): its size
    class, flags and the median duration of the latest approved phases of a similar shape."""
    rows = conn.query_all(f"SELECT {', '.join(PHASE_COLUMNS)} FROM phase_queue ORDER BY band, seq, initiative, phase")
    return _with_estimates(conn, [_decode(PHASE_COLUMNS, r) for r in rows])


_HISTORY_LIMIT = 50  # the latest approved phases a ready phase's estimate is read from


def _duration(row: Row) -> int | None:
    """Seconds from claim to finish, None when the row holds no claim stamp or the span is not positive."""
    try:
        seconds = phase_pick.seconds(str(row["claimed_at"]), str(row["updated_at"]))
    except ValueError:
        return None
    return seconds if seconds > 0 else None


def _shapes(conn: Connection, rows: Sequence[Row]) -> dict[Key, phase_cost.PhaseShape]:
    """Edge. The shape of each row's phase: its task count (`work_items`), the suite its step rows show (any `suite`
    row is the full suite, `phase_lane`) and whether it runs the phase smoke (a `smoke` row, or a build phase)."""
    initiatives = sorted({str(r["initiative"]) for r in rows})
    p = conn.dialect.placeholder
    marks = ", ".join(p for _ in initiatives)
    counts = {
        (str(i), str(ph)): int(str(n))
        for i, ph, n in conn.query_all(
            f"SELECT initiative, phase, COUNT(*) FROM work_items WHERE kind = 'task' AND initiative IN ({marks}) "
            "GROUP BY initiative, phase", tuple(initiatives))
    }
    seen = {
        (str(k), str(i), str(ph))
        for k, i, ph in conn.query_all(
            f"SELECT DISTINCT kind, initiative, phase FROM step_results WHERE kind IN ('smoke', 'suite') "
            f"AND initiative IN ({marks})", tuple(initiatives))
    }
    return {
        (str(r["initiative"]), str(r["phase"])): phase_cost.PhaseShape(
            task_count=counts.get((str(r["initiative"]), str(r["phase"])), 0),
            suites=(phase_cost.FULL_SUITE,) if ("suite", str(r["initiative"]), str(r["phase"])) in seen else (),
            runs_smoke=r["kind"] == "build" or ("smoke", str(r["initiative"]), str(r["phase"])) in seen,
        )
        for r in rows
    }


def _with_estimates(conn: Connection, rows: list[Row]) -> list[Row]:
    """Edge. `rows` with an `estimate` on each ready one; the history is the approved finished rows among them."""
    ready = [r for r in rows if r["state"] == "ready"]
    if not ready:
        return rows
    done = sorted((r for r in rows if r["state"] == "finished" and r["outcome"] == "approved"),
                  key=lambda r: str(r["updated_at"]), reverse=True)[:_HISTORY_LIMIT]
    timed = [(r, d) for r in done if (d := _duration(r)) is not None]
    shapes = _shapes(conn, [*ready, *(r for r, _ in timed)])
    history = [phase_cost.Finished(shapes[(str(r["initiative"]), str(r["phase"]))], d) for r, d in timed]
    return [
        {**r, "estimate": phase_cost.as_dict(phase_cost.estimate(shapes[(str(r["initiative"]), str(r["phase"]))], history))}
        if r["state"] == "ready" else r
        for r in rows
    ]


def get_row(conn: Connection, initiative: str, phase: str) -> Row | None:
    """Edge. One phase's row, None when it has none."""
    p = conn.dialect.placeholder
    found = conn.query_one(
        f"SELECT {', '.join(PHASE_COLUMNS)} FROM phase_queue WHERE initiative = {p} AND phase = {p}", (initiative, phase)
    )
    return None if found is None else _decode(PHASE_COLUMNS, found)


# -- the chair's side ---------------------------------------------------------------------------------------------

def _new_row(change: Mapping[str, object], by: str, now: str) -> tuple[object, ...]:
    values: dict[str, object] = {
        "initiative": change["initiative"], "phase": change["phase"], "kind": change.get("kind") or "build",
        "repo": change.get("repo") or "", "base_ref": change.get("base_ref") or "", "branch": change.get("branch") or "",
        "requires_json": json_text(list(cast("Sequence[str]", change.get("requires") or []))), "state": "ready",
        "outcome": "", "reason": change.get("reason") or "", "band": change.get("band", 1), "seq": change.get("seq", 0),
        "budget_usd": change.get("budget_usd", 0.0), "queued_at": now, "ready_at": now, "claimed_by": "",
        "claim_epoch": 0, "run_id": "", "claimed_at": "", "heartbeat_at": "", "lease_until": "", "attempts": 0,
        "updated_at": now, "updated_by": by, "cartridge_sha": change.get("cartridge_sha") or "",
    }
    return tuple(values[c] for c in PHASE_COLUMNS)


def _apply(conn: Connection, change: Mapping[str, object], by: str, now: str) -> bool:
    """`insert` adds a ready row and leaves an existing one alone. `update` rewrites a waiting or ready row's
    requirements and order, never a claimed one's. `reopen` makes a finished or withdrawn row ready again, only while
    it is still the row the chair saw (same epoch), claimable at once with its attempts back at 0: work that came back
    is a new episode, and the last one's claims must not fail it before it runs, nor its review rounds finish it, so a
    reopen from `finished` also ends the last episode in `review_rounds` (`_close_episode`). A reopen from `cancelled`
    does not: a withdraw is a hold released (often the hard stop on spend, flapping), not work that came back, and
    ending the episode there would hand the phase fresh rounds on every flap. `review` makes claimable again a row an
    older worker parked `built` (L1, before the lane reviewed its own phase), and counts an attempt: that worker's
    park gives its claim's attempt back, so without it an old worker and this chair would claim, park and requeue the
    row forever; with it each round costs one and the row runs out (`exhaust`). A `review` that carries `band` and `seq`
    moves the row there too (the chair's order pass, `chair_phase_queue.placements`). `rereview` makes claimable again
    an initiative review its lane finished `revised` (D2, `initiative_review`), once the revision phase it asked for has
    merged: the same episode, so no round is closed and the rounds already held count towards its cap. `withdraw`
    takes a waiting or ready row out of the queue (state `cancelled`: its phase is held, closed or over budget), never
    a claimed one. `exhaust` finishes as failed a row whose claims ran out while nobody holds it
    (`phase_pick.exhausted`, in SQL). `mark_lost` writes the chair's "run lost" mark (`phase_pick.lost_reason`) as the
    reason of a claim whose lease lapsed with nobody taking it over: only the reason, only of the epoch the chair saw,
    only while it is still lapsed, so a worker that claims meanwhile is never touched. `tell_gave_up` marks told the
    lost-lane refund tag of a ready row whose episode spent its refunds (`phase_pick.gave_up_alarm`): only while the
    row's reason is still the one the chair saw (`seen`), so a worker's claim or release meanwhile is never touched.
    A `reopen` of the initiative review's row (`phase_pick.REVIEW_PHASE`) leaves it `waiting`, not ready, while a row of
    its initiative holds it (`phase_pick.review_held`), a task with no queue row yet included; `release` makes a
    `waiting` row ready once nothing does.
    Each is conditional on the state it moves from, so a repeat changes nothing. `insert`, `reopen`, `review` and
    `rereview` stamp the `cartridge_sha` the change carries, so a phase queued again builds with the snapshot
    published for that queue; a change with none leaves the row's sha as it was."""
    p = conn.dialect.placeholder
    op, initiative, phase = change["op"], change["initiative"], change["phase"]
    requires = json_text(list(cast("Sequence[str]", change.get("requires") or [])))
    reason = change.get("reason") or ""
    if op == "insert":
        sql = insert_ignore(conn.dialect, "phase_queue", PHASE_COLUMNS, ("initiative", "phase"))
        return conn.execute(sql, _new_row(change, by, now)) == 1
    if op == "update":
        return conn.execute(
            f"UPDATE phase_queue SET requires_json = {p}, band = {p}, seq = {p}, repo = {p}, updated_at = {p}, "
            f"updated_by = {p} WHERE initiative = {p} AND phase = {p} AND state IN ('waiting', 'ready')",
            (requires, change.get("band", 1), change.get("seq", 0), change.get("repo") or "", now, by, initiative, phase),
        ) == 1
    sha = str(change.get("cartridge_sha") or "")  # a re-queue that carries one restamps the row; none keeps its own
    pin_sql, pin_args = (f", cartridge_sha = {p}", (sha,)) if sha else ("", ())
    if op == "reopen":
        held = phase_pick.review_held(
            {"phase": phase, "initiative": initiative}, _siblings_of(conn, [str(initiative)]),
            task_commits(conn, [str(initiative)]),
        )
        reopened = "waiting" if held else "ready"

        def reopen_from(state: str) -> bool:
            return conn.execute(
                f"UPDATE phase_queue SET state = {p}, outcome = '', reason = {p}, requires_json = {p}, band = {p}, "
                f"seq = {p}, ready_at = {p}, attempts = 0, updated_at = {p}, updated_by = {p}{pin_sql} "
                f"WHERE initiative = {p} AND phase = {p} AND state = {p} AND claim_epoch = {p}",
                (reopened, reason, requires, change.get("band", 1), change.get("seq", 0), now, now, by, *pin_args,
                 initiative, phase, state, change.get("epoch", 0)),
            ) == 1

        if reopen_from("finished"):
            _close_episode(conn, str(initiative), str(phase), str(reason), by, now)
            return True
        return reopen_from("cancelled")
    if op == "review":
        placed = "band" in change and "seq" in change  # the chair's order pass placed it (C5); else it keeps its place
        return conn.execute(
            f"UPDATE phase_queue SET state = 'ready', reason = {p}, ready_at = {p}, attempts = attempts + 1, "
            f"{f'band = {p}, seq = {p}, ' if placed else ''}updated_at = {p}, updated_by = {p}{pin_sql} "
            f"WHERE initiative = {p} AND phase = {p} AND state = 'built' AND claim_epoch = {p}",
            (reason, now, *((change["band"], change["seq"]) if placed else ()), now, by, *pin_args, initiative, phase,
             change.get("epoch", 0)),
        ) == 1
    if op == initiative_review.REREVIEW_OP:
        return conn.execute(
            f"UPDATE phase_queue SET state = 'ready', outcome = '', reason = {p}, ready_at = {p}, attempts = 0, "
            f"updated_at = {p}, updated_by = {p}{pin_sql} WHERE initiative = {p} AND phase = {p} AND state = 'finished' "
            f"AND outcome = 'revised' AND claim_epoch = {p}",
            (reason, now, now, by, *pin_args, initiative, phase, change.get("epoch", 0)),
        ) == 1
    if op == "release":
        return conn.execute(
            f"UPDATE phase_queue SET state = 'ready', reason = {p}, ready_at = {p}, updated_at = {p}, updated_by = {p} "
            f"WHERE initiative = {p} AND phase = {p} AND state = 'waiting'",
            (reason, now, now, by, initiative, phase),
        ) == 1
    if op == "withdraw":
        return conn.execute(
            f"UPDATE phase_queue SET state = 'cancelled', reason = {p}, updated_at = {p}, updated_by = {p} "
            f"WHERE initiative = {p} AND phase = {p} AND state IN ('waiting', 'ready')",
            (reason, now, by, initiative, phase),
        ) == 1
    if op == "mark_lost":
        return conn.execute(
            f"UPDATE phase_queue SET reason = {p}, updated_at = {p}, updated_by = {p} WHERE initiative = {p} "
            f"AND phase = {p} AND state = 'claimed' AND claim_epoch = {p} AND lease_until < {p} AND reason <> {p}",
            (reason, now, by, initiative, phase, change.get("epoch", 0), now, reason),
        ) == 1
    if op == "tell_gave_up":
        return conn.execute(
            f"UPDATE phase_queue SET reason = {p}, updated_at = {p}, updated_by = {p} WHERE initiative = {p} "
            f"AND phase = {p} AND state = 'ready' AND reason = {p}",
            (reason, now, by, initiative, phase, change.get("seen") or ""),
        ) == 1
    if op == "exhaust":
        return conn.execute(
            f"UPDATE phase_queue SET state = 'finished', outcome = 'failed', reason = {p}, lease_until = '', "
            f"updated_at = {p}, updated_by = {p} WHERE initiative = {p} AND phase = {p} AND attempts >= {p} "
            f"AND (state = 'ready' OR (state = 'claimed' AND lease_until < {p}))",
            (reason, now, by, initiative, phase, phase_pick.MAX_ATTEMPTS, now),
        ) == 1
    raise ValueError(f"unknown phase queue change {op!r}")


def _siblings_of(conn: Connection, initiatives: Sequence[str]) -> list[Row]:
    """Edge. Every row of `initiatives` but its initiative review's, for `phase_pick.review_held`."""
    if not initiatives:
        return []
    p = conn.dialect.placeholder
    marks = ", ".join(p for _ in initiatives)
    found = conn.query_all(
        f"SELECT {', '.join(PHASE_COLUMNS)} FROM phase_queue WHERE initiative IN ({marks}) AND phase <> {p}",
        (*initiatives, phase_pick.REVIEW_PHASE),
    )
    return [_decode(PHASE_COLUMNS, r) for r in found]


def _close_episode(conn: Connection, initiative: str, phase: str, reason: str, by: str, now: str) -> None:
    """Edge. End the phase's review episode: a `reopened` row one round past its last (`review_loop.REOPENED`), so a
    lane of the reopened phase counts only the rounds after it (`review_loop.episode`). Nothing when the phase has no
    round yet, or its last row already ends an episode. The initiative review's row (`initiative_review.QUEUE_PHASE`)
    ends the initiative's own episode, whose rounds are under phase ''."""
    rounds = initiative_review.rounds_phase(phase)
    last = last_round(conn, initiative, rounds)
    if last is not None and last[1] != review_loop.REOPENED:
        put_round(conn, round_row(initiative=initiative, phase=rounds, round_=last[0] + 1, verdict=review_loop.REOPENED,
                                  reason=reason, worker=by, decided_at=now))


def apply_changes(conn: Connection, changes: Sequence[Mapping[str, object]], by: str) -> int:
    """Edge. The chair's changes (`chair_phase_queue.changes`) in one transaction at the store's time; the rows changed."""
    with conn.transaction():
        now = store_now(conn)
        return sum(_apply(conn, change, by, now) for change in changes)


# -- the operator's side ------------------------------------------------------------------------------------------

def _key_of(row: Mapping[str, object]) -> Key:
    return str(row["initiative"]), str(row["phase"])


def removal_plan(rows: Sequence[Mapping[str, object]], initiative: str, now: str) -> tuple[list[Key], list[tuple[Key, str]]]:
    """Pure. For one initiative's phase rows: the (initiative, phase) keys a removal finishes, and the live claims as (key, worker).

    A row nobody holds is `waiting`, `ready`, `built` (an older worker's park, which the chair would queue again), or
    `claimed` with a lapsed lease (the lane that held it is gone). A live claim has a worker on it now, so the removal
    waits for it. Finished and withdrawn rows are left alone."""
    mine = [r for r in rows if r["initiative"] == initiative]
    live = [r for r in mine if r["state"] == "claimed" and str(r["lease_until"]) >= now]
    free = [r for r in mine if r["state"] in ("waiting", "ready", "built") or (r["state"] == "claimed" and str(r["lease_until"]) < now)]
    return [_key_of(r) for r in free], [(_key_of(r), str(r["claimed_by"])) for r in live]


def plan_removal(conn: Connection, initiative: str) -> tuple[list[Key], list[tuple[Key, str]]]:
    """Edge. The `removal_plan` of one initiative's rows at the store's time."""
    return removal_plan(list_rows(conn), initiative, store_now(conn))


def _finish_unheld_row(conn: Connection, initiative: str, phase: str, by: str, reason: str, now: str) -> int:
    """Edge. Finish one phase row nobody holds with outcome `removed`; the rows finished (0 or 1). The UPDATE names the
    states it moves from, so a row a worker holds with a live lease is left alone. The caller owns the transaction."""
    p = conn.dialect.placeholder
    return conn.execute(
        f"UPDATE phase_queue SET state = 'finished', outcome = 'removed', reason = {p}, lease_until = '', "
        f"updated_at = {p}, updated_by = {p} WHERE initiative = {p} AND phase = {p} "
        f"AND (state IN ('waiting', 'ready', 'built') OR (state = 'claimed' AND lease_until < {p}))",
        (reason, now, by, initiative, phase, now),
    )


def finish_unheld_phase(conn: Connection, initiative: str, phase: str, by: str, reason: str) -> int:
    """Edge. Finish one phase's unheld row with outcome `removed` and `reason`; the rows finished (0 or 1)."""
    with conn.transaction():
        return _finish_unheld_row(conn, initiative, phase, by, reason, store_now(conn))


def finish_removed(conn: Connection, initiative: str, by: str, reason: str) -> int:
    """Edge. Finish the initiative's unheld rows with outcome `removed` and the operator's reason, in one transaction; the rows
    finished. Each UPDATE names the state it moves from, so a row a worker claimed meanwhile is left alone."""
    with conn.transaction():
        now = store_now(conn)
        free, _live = removal_plan(list_rows(conn), initiative, now)
        return sum(_finish_unheld_row(conn, i, ph, by, reason, now) for i, ph in free)


# -- the worker's side --------------------------------------------------------------------------------------------

def claim_next(conn: Connection, worker: str, capabilities: Sequence[str], free: int,
               lease_s: int = phase_pick.LEASE_S) -> Claim | None:
    """Edge. Claim the next phase `worker` qualifies for, in one transaction, on a `lease_s` lease; None when it has no
    free lane or none.

    Claimable rows are read a page of `phase_pick.CANDIDATES` at a time in (band, seq) order, without a lock, and
    `phase_pick.choices` keeps those the worker meets; a page with none it meets is paged past, so phases nobody here
    can run never starve the rest. Each choice is then locked alone, `FOR UPDATE SKIP LOCKED` on Postgres (sqlite's
    BEGIN IMMEDIATE serialises instead), re-checked as claimable, and taken by one conditional UPDATE: the epoch goes
    up by one and the attempt is counted, and the chair's "run lost" mark of the claim before it, when the row carries
    one, is cleared: it was that claim's, not this one's. A row another worker holds locked, or claimed since the read, is skipped
    for the next, so two claimers never wait on each other and never take the same row."""
    if free <= 0:
        return None
    p = conn.dialect.placeholder
    claimable_sql = (
        f"((state = 'ready' AND ready_at <= {p}) OR (state = 'claimed' AND lease_until < {p})) AND attempts < {p}"
    )
    with conn.transaction():
        now = store_now(conn)
        page_args = (now, now, phase_pick.MAX_ATTEMPTS)
        for offset in range(0, _MAX_PAGES * phase_pick.CANDIDATES, phase_pick.CANDIDATES):
            page = conn.query_all(
                f"SELECT {', '.join(PHASE_COLUMNS)} FROM phase_queue WHERE {claimable_sql} "
                f"ORDER BY band, seq, initiative, phase LIMIT {phase_pick.CANDIDATES} OFFSET {offset}",
                page_args,
            )
            rows = [_decode(PHASE_COLUMNS, r) for r in page]
            reviews = sorted({str(r["initiative"]) for r in rows if r["phase"] == phase_pick.REVIEW_PHASE})
            held_by = (_siblings_of(conn, reviews), task_commits(conn, reviews))
            for chosen in phase_pick.choices(rows, capabilities, free, now, *held_by):
                initiative, phase = str(chosen["initiative"]), str(chosen["phase"])
                locked = conn.query_one(
                    f"SELECT initiative FROM phase_queue WHERE initiative = {p} AND phase = {p} AND {claimable_sql}"
                    f"{conn.dialect.skip_locked}",
                    (initiative, phase, *page_args),
                )
                if locked is None:
                    continue
                until = phase_pick.lease(now, lease_s)
                taken = conn.execute(
                    f"UPDATE phase_queue SET state = 'claimed', claimed_by = {p}, claim_epoch = claim_epoch + 1, "
                    f"run_id = '', claimed_at = {p}, heartbeat_at = {p}, lease_until = {p}, attempts = attempts + 1, "
                    f"reason = CASE WHEN reason LIKE {p} THEN '' ELSE reason END, "
                    f"updated_at = {p}, updated_by = {p} WHERE initiative = {p} AND phase = {p} AND {claimable_sql}",
                    (worker, now, now, until, f"{phase_pick.RUN_LOST}:%", now, worker, initiative, phase, *page_args),
                )
                row = get_row(conn, initiative, phase) if taken == 1 else None
                if row is not None:
                    epoch = row.get("claim_epoch")
                    return Claim(initiative, phase, epoch if isinstance(epoch, int) else 0, until, row)
            if len(page) < phase_pick.CANDIDATES:
                return None
    return None


def _fence(p: str) -> str:
    return (f"WHERE initiative = {p} AND phase = {p} AND claimed_by = {p} AND claim_epoch = {p} "
            f"AND state = 'claimed' AND lease_until > {p}")


def heartbeat(conn: Connection, claim: Claim, worker: str, lease_s: int = phase_pick.LEASE_S) -> str | None:
    """Edge. Renew the claim's lease, `lease_s` from the store's clock; the new lease, or None when the claim is gone
    (another worker holds it, or it lapsed). A lapsed lease is never revived."""
    p = conn.dialect.placeholder
    with conn.transaction():
        now = store_now(conn)
        until = phase_pick.lease(now, lease_s)
        changed = conn.execute(
            f"UPDATE phase_queue SET heartbeat_at = {p}, lease_until = {p} {_fence(p)}",
            (now, until, claim.initiative, claim.phase, worker, claim.epoch, now),
        )
    return until if changed == 1 else None


def set_run(conn: Connection, claim: Claim, worker: str, run_id: str) -> bool:
    """Edge. Name the run this claim started; False when the claim is gone."""
    p = conn.dialect.placeholder
    with conn.transaction():
        now = store_now(conn)
        return conn.execute(
            f"UPDATE phase_queue SET run_id = {p}, updated_at = {p} {_fence(p)}",
            (run_id, now, claim.initiative, claim.phase, worker, claim.epoch, now),
        ) == 1


def finish(conn: Connection, claim: Claim, worker: str, outcome: str, reason: str) -> bool:
    """Edge. Close the claim as `finished` with `outcome` (approved, quarantined or failed): the ack, or a permanent
    nack. False when the claim is gone, so a stale worker's finish changes nothing."""
    p = conn.dialect.placeholder
    with conn.transaction():
        now = store_now(conn)
        return conn.execute(
            f"UPDATE phase_queue SET state = 'finished', outcome = {p}, reason = {p}, lease_until = '', "
            f"updated_at = {p}, updated_by = {p} {_fence(p)}",
            (outcome, reason, now, worker, claim.initiative, claim.phase, worker, claim.epoch, now),
        ) == 1


def release(conn: Connection, claim: Claim, worker: str, reason: str, wait_s: int, *, refund: bool = False) -> bool:
    """Edge. The retryable nack: give the claim back as `ready`, claimable again `wait_s` seconds from now. The
    attempt stays counted (the claim counted it) unless `refund`: a refused launch, or a worker told to stop, costs
    the phase nothing. The epoch stays, so the next claim is a new epoch."""
    p = conn.dialect.placeholder
    back = ", attempts = attempts - 1" if refund else ""
    with conn.transaction():
        now = store_now(conn)
        return conn.execute(
            f"UPDATE phase_queue SET state = 'ready', claimed_by = '', lease_until = '', reason = {p}, ready_at = {p}, "
            f"updated_at = {p}, updated_by = {p}{back} {_fence(p)}",
            (reason, phase_pick.lease(now, wait_s), now, worker, claim.initiative, claim.phase, worker, claim.epoch, now),
        ) == 1


def live_claims(conn: Connection) -> list[Row]:
    """Edge. Every claim whose lease has not lapsed by the store's clock, any worker's."""
    p = conn.dialect.placeholder
    now = store_now(conn)
    rows = conn.query_all(
        f"SELECT {', '.join(PHASE_COLUMNS)} FROM phase_queue WHERE state = 'claimed' AND lease_until > {p} "
        "ORDER BY band, seq, initiative, phase",
        (now,),
    )
    return [_decode(PHASE_COLUMNS, r) for r in rows]


# -- the lane's side: every write it makes is fenced on the claim its worker holds --------------------------------

def held(conn: Connection, initiative: str, phase: str, worker: str, epoch: int, margin_s: int | None = 0) -> bool:
    """Edge. Whether `worker` still holds the claim at `epoch` with at least `margin_s` seconds of its lease left, by
    the store's clock; with `margin_s` None, the margin the claim's own lease gives its lane (`phase_pick.margin_of`).
    A plain read: it never waits on a row lock another session holds, but it does wait on a table lock that blocks
    reads (ACCESS EXCLUSIVE: an ALTER TABLE, a VACUUM FULL, a REINDEX), as long as the session's lock bound allows."""
    now = store_now(conn)
    row = get_row(conn, initiative, phase)
    margin = phase_pick.margin_of(row) if margin_s is None else margin_s
    return phase_pick.fenced(row, worker, epoch, phase_pick.lease(now, margin))


def lease_left(conn: Connection, initiative: str, phase: str, worker: str, epoch: int) -> tuple[int, int] | None:
    """Edge. (seconds of lease left, the margin its lane stops at) by the store's clock while `worker` holds the claim
    at `epoch` (`phase_pick.lease_left`, `phase_pick.margin_of`); None when it does not. A plain read, as `held`'s."""
    now = store_now(conn)
    row = get_row(conn, initiative, phase)
    left = phase_pick.lease_left(row, worker, epoch, now)
    return None if left is None else (left, phase_pick.margin_of(row))


def put_steps_fenced(conn: Connection, rows: Sequence[StepRow], worker: str, epoch: int,
                     rounds: Sequence[Mapping[str, object]] = (), *, claimed: str | None = None) -> bool:
    """Edge. Insert step rows and review rounds (`store_steps.put_round`; both insert-ignore, so a repeat changes
    nothing) only while `worker` holds the claim at `epoch`, in one transaction: a round is never written without the
    review step it rests on. False, with nothing written, when it does not. The claim row is read under a share lock
    (Postgres; sqlite serialises every writer), so a takeover cannot commit between the check and the insert. Each
    row's `finished_at` (a round's `decided_at`) is the store's time of this write, and its `started_at` too when the
    row has none. `claimed` is the claimed row's phase when the rows are under another (the initiative review's rows
    are the initiative's own, phase '', and its claim is `initiative_review.QUEUE_PHASE`'s); else the rows' own."""
    if not rows and not rounds:
        return True
    p = conn.dialect.placeholder
    first: Mapping[str, object] = rows[0] if rows else rounds[0]
    initiative, phase = first["initiative"], first["phase"] if claimed is None else claimed
    with conn.transaction():
        now = store_now(conn)
        found = conn.query_one(
            f"SELECT {', '.join(PHASE_COLUMNS)} FROM phase_queue WHERE initiative = {p} AND phase = {p}"
            f"{conn.dialect.share_lock}",
            (initiative, phase),
        )
        if not phase_pick.fenced(None if found is None else _decode(PHASE_COLUMNS, found), worker, epoch, now):
            return False
        for row in rows:
            put_step(conn, cast(StepRow, {**row, "finished_at": now, "started_at": row["started_at"] or now}))
        for round_ in rounds:
            put_round(conn, {**round_, "decided_at": now})
    return True


def last_round(conn: Connection, initiative: str, phase: str) -> tuple[int, str] | None:
    """Edge. The phase's last completed review round as (round, verdict), None before its first."""
    p = conn.dialect.placeholder
    found = conn.query_one(
        f"SELECT round, verdict FROM review_rounds WHERE initiative = {p} AND phase = {p} ORDER BY round DESC LIMIT 1",
        (initiative, phase),
    )
    return None if found is None else (int(str(found[0])), str(found[1]))


def review_rounds(conn: Connection, initiative: str, phase: str) -> list[Row]:
    """Edge. Every review round of the phase, every episode's, oldest first, as {round, verdict, reason, head_sha,
    revision_json (decoded), cost_usd, run_id}: what `review_loop.rounds_of` reads."""
    p = conn.dialect.placeholder
    columns = ("round", "verdict", "reason", "head_sha", "revision_json", "cost_usd", "run_id")
    rows = conn.query_all(
        f"SELECT {', '.join(columns)} FROM review_rounds WHERE initiative = {p} AND phase = {p} ORDER BY round",
        (initiative, phase),
    )
    return [{**dict(zip(columns, r, strict=True)), "revision_json": json_load(r[4])} for r in rows]


def phase_rounds(conn: Connection, initiative: str) -> list[Row]:
    """Edge. Every review round of every phase of the initiative (not its own review's, under phase ''), as
    {phase, round, verdict, reason}: what `initiative_review.fat_left` reads."""
    p = conn.dialect.placeholder
    columns = ("phase", "round", "verdict", "reason")
    rows = conn.query_all(
        f"SELECT {', '.join(columns)} FROM review_rounds WHERE initiative = {p} AND phase <> {p} ORDER BY phase, round",
        (initiative, ""),
    )
    return [dict(zip(columns, r, strict=True)) for r in rows]


def intake_titles(conn: Connection, titles: Sequence[str]) -> set[str]:
    """Edge. Which of `titles` a filed intake row (`work_items.kind = 'intake'`) already carries."""
    if not titles:
        return set()
    p = conn.dialect.placeholder
    rows = conn.query_all(
        f"SELECT title FROM work_items WHERE kind = 'intake' AND title IN ({', '.join(p for _ in titles)})", tuple(titles)
    )
    return {str(r[0]) for r in rows}


def task_commits(conn: Connection, initiatives: Sequence[str]) -> list[Row]:
    """Edge. The task rows of the named initiatives as the chair's approvals read them: {initiative, task_id, phase,
    state, merged_commit ('' for none)}."""
    if not initiatives:
        return []
    p = conn.dialect.placeholder
    columns = ("initiative", "task_id", "phase", "state", "merged_commit")
    rows = conn.query_all(
        f"SELECT {', '.join(columns)} FROM work_items WHERE kind = 'task' "
        f"AND initiative IN ({', '.join(p for _ in initiatives)}) ORDER BY initiative, task_id",
        tuple(initiatives),
    )
    return [{**dict(zip(columns, r, strict=True)), "merged_commit": r[4] or ""} for r in rows]


def host_threads(conn: Connection, name: str) -> int:
    """Edge. The operator's thread budget for the machine `name` (`hosts.threads`); 0, which means its cores, when
    it has no row or set none."""
    found = conn.query_one(f"SELECT threads FROM hosts WHERE name = {conn.dialect.placeholder}", (name,))
    value = None if found is None else found[0]
    return value if isinstance(value, int) and value > 0 else 0


def rollup_rows(conn: Connection, initiatives: Sequence[str]) -> list[Row]:
    """Edge. Every roll-up step that put a commit on its phase branch, of the named initiatives, as {initiative,
    phase, task_id, subject_sha, run_id, finished_at}, oldest first."""
    if not initiatives:
        return []
    p = conn.dialect.placeholder
    columns = ("initiative", "phase", "task_id", "subject_sha", "run_id", "finished_at")
    rows = conn.query_all(
        f"SELECT {', '.join(columns)} FROM step_results WHERE kind = 'rollup' AND ok = 1 AND subject_sha <> '' "
        f"AND initiative IN ({', '.join(p for _ in initiatives)}) ORDER BY finished_at, run_id, step",
        tuple(initiatives),
    )
    return [dict(zip(columns, r, strict=True)) for r in rows]


def suite_rows(conn: Connection, initiative: str, phase: str = initiative_review.ROUNDS_PHASE) -> list[Row]:
    """Edge. The `suite` step rows of every run, of the initiative itself (phase '') unless `phase` names one, in the
    shape `smoke_rows` gives, oldest first: what `initiative_review.suite_at` reads."""
    return _kind_rows(conn, "suite", initiative, phase, "")


def smoke_rows(conn: Connection, initiative: str, phase: str, run_id: str = "") -> list[Row]:
    """Edge. The phase's `smoke` step rows, of every run or only `run_id`'s, as {run_id, round, ok, verdict,
    subject_sha, result_json (decoded), finished_at, worker}, oldest first."""
    return _kind_rows(conn, "smoke", initiative, phase, run_id)


def task_attempt_rows(conn: Connection, initiative: str, phase: str, task: str) -> list[Row]:
    """Edge. The task's `handoff` and `checks` step rows of the phase's current episode, passed or failed, of every
    run: those written after the last `reopened` round (`review_loop.REOPENED`; every one when the phase was never
    reopened), as {run_id, step, kind, ok, result_json (decoded), finished_at}, oldest first. What
    `lane_feedback.refusal_feedback` reads: a refusal a later passing handoff or checks answered is no longer news."""
    p = conn.dialect.placeholder
    columns = ("run_id", "step", "kind", "ok", "result_json", "finished_at")
    rows = conn.query_all(
        f"SELECT {', '.join(columns)} FROM step_results WHERE initiative = {p} AND phase = {p} AND task_id = {p} "
        f"AND kind IN ({p}, {p}) AND finished_at > COALESCE((SELECT MAX(decided_at) FROM review_rounds "
        f"WHERE initiative = {p} AND phase = {p} AND verdict = {p}), '') ORDER BY finished_at, run_id, step",
        (initiative, phase, task, "handoff", "checks", initiative, initiative_review.rounds_phase(phase),
         review_loop.REOPENED),
    )
    return [{**dict(zip(columns, r, strict=True)), "result_json": json_load(r[4])} for r in rows]


def task_run_rows(conn: Connection, initiative: str, phase: str, task: str, run_id: str) -> list[Row]:
    """Edge. Every step row run `run_id` wrote for the task, passed or failed, as {step, kind, ok, verdict,
    result_json (decoded), finished_at}, oldest first: what `phase_pick.revision_failure` reads of a revision task."""
    p = conn.dialect.placeholder
    columns = ("step", "kind", "ok", "verdict", "result_json", "finished_at")
    rows = conn.query_all(
        f"SELECT {', '.join(columns)} FROM step_results WHERE initiative = {p} AND phase = {p} AND task_id = {p} "
        f"AND run_id = {p} ORDER BY finished_at, step",
        (initiative, phase, task, run_id),
    )
    return [{**dict(zip(columns, r, strict=True)), "result_json": json_load(r[4])} for r in rows]


def _kind_rows(conn: Connection, kind: str, initiative: str, phase: str, run_id: str) -> list[Row]:
    p = conn.dialect.placeholder
    columns = ("run_id", "round", "ok", "verdict", "subject_sha", "result_json", "finished_at", "worker")
    own = f" AND run_id = {p}" if run_id else ""
    rows = conn.query_all(
        f"SELECT {', '.join(columns)} FROM step_results WHERE kind = {p} AND initiative = {p} AND phase = {p}{own} "
        f"ORDER BY finished_at, run_id, step",
        (kind, initiative, phase, *((run_id,) if run_id else ())),
    )
    return [{**dict(zip(columns, r, strict=True)), "result_json": json_load(r[5])} for r in rows]


# -- the registry -------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Registration:
    """What `register` did. `verdict` is `worker_identity.takeover`'s; `row` is the row written, None when refused;
    `prior` is the row of the name as it stood before (None when there was none), so the caller can say whose it was."""

    verdict: worker_identity.Verdict
    row: Row | None
    prior: Row | None

    @property
    def ok(self) -> bool:
        return self.row is not None


def register(conn: Connection, name: str, capabilities: Sequence[str], lanes: int, state: str, version: str,
             doctor: Json, *, machine_id: str) -> Registration:
    """Edge. Write the worker's own row: what it can run and how many lanes, and the machine it runs on, stamped by
    the store's clock. `started_at` is kept from the first write while the worker stays up, so a re-registration after
    a doctor run is a repeat. Another machine's live row of the same name is never written over
    (`worker_identity.takeover`): the registration is refused, with nothing written."""
    p = conn.dialect.placeholder
    # The row read is locked until the write commits (sqlite's BEGIN IMMEDIATE already serialises every writer), so
    # nothing changes it between the decision and the write. A name with no row yet has nothing to lock: its first
    # write is an insert-ignore, and the one of two concurrent registers that loses it decides again on the row the
    # winner wrote.
    lock = " FOR UPDATE" if conn.dialect.name == "postgres" else ""
    read = f"SELECT {', '.join(WORKER_COLUMNS)} FROM workers WHERE name = {p}{lock}"
    with conn.transaction():
        now = store_now(conn)
        for _ in range(2):
            found = conn.query_one(read, (name,))
            prior = None if found is None else _decode(WORKER_COLUMNS, found)
            verdict = worker_identity.takeover(prior, machine_id, now)
            if verdict not in worker_identity.TAKES:
                return Registration(verdict, None, prior)
            kept = verdict == "same" and prior is not None and prior["state"] == "up" and state == "up" and prior["started_at"]
            row: Row = {
                "name": name, "capabilities_json": sorted(set(capabilities)), "lanes": lanes, "threads": 0,
                "state": state, "version": version, "doctor_json": doctor, "doctor_at": now,
                "started_at": str(prior["started_at"]) if kept and prior is not None else now, "beat_at": now,
                "machine_id": machine_id, "cartridge_sha": str(prior["cartridge_sha"]) if prior is not None else "",
            }
            values = [json_text(row[c]) if c in _JSON_COLUMNS else row[c] for c in WORKER_COLUMNS]
            if prior is None:
                if conn.execute(insert_ignore(conn.dialect, "workers", WORKER_COLUMNS, ("name",)), values) == 1:
                    return Registration(verdict, row, prior)
                continue  # another register inserted the name first: decide again on its row, now locked
            conn.execute(upsert(conn.dialect, "workers", WORKER_COLUMNS, ("name",)), values)
            return Registration(verdict, row, prior)
    raise RuntimeError(f"the workers row of {name} was inserted and then not found")


@dataclass(frozen=True)
class Forgotten:
    """What `forget_worker` did: `worker_identity.forget`'s verdict, and the row as it stood before."""

    verdict: worker_identity.ForgetVerdict
    prior: Row | None


def forget_worker(conn: Connection, name: str, *, force: bool = False) -> Forgotten:
    """Edge. `cox worker forget`: mark the row of `name` stopping, so the next start of that name takes it over
    (`worker_identity.takeover`'s `stopped`). Decided on the row as read, locked until the write commits; a row that
    records a machine and was beaten recently is left alone unless `force` (`worker_identity.forget`)."""
    p = conn.dialect.placeholder
    lock = " FOR UPDATE" if conn.dialect.name == "postgres" else ""
    with conn.transaction():
        now = store_now(conn)
        found = conn.query_one(f"SELECT {', '.join(WORKER_COLUMNS)} FROM workers WHERE name = {p}{lock}", (name,))
        prior = None if found is None else _decode(WORKER_COLUMNS, found)
        verdict = worker_identity.forget(prior, now, force)
        if verdict == "forget":
            conn.execute(f"UPDATE workers SET state = 'stopping' WHERE name = {p} AND state = 'up'", (name,))
    return Forgotten(verdict, prior)


@dataclass(frozen=True)
class Reopened:
    """What `reopen_phase` did: `phase_reopen.verdict`'s verdict, the row before, and the row after (the row before
    when nothing was written)."""

    verdict: phase_reopen.Verdict
    prior: Row | None
    after: Row | None


def reopen_phase(conn: Connection, initiative: str, phase: str, by: str, why: str, *, dry_run: bool = False,
                 cartridge_sha: str | None = None) -> Reopened:
    """Edge. `cox worker reopen`: put a phase that finished failed back to ready with its attempts at
    0, through the chair's own `reopen` write (`_apply`), which ends its last review episode; `by` and `why` become
    the row's `updated_by` and reason (`phase_reopen.reason`). Decided on the row as read, locked until the write
    commits (`phase_reopen.verdict`): nothing is written for any other verdict, nor with `dry_run`. A `cartridge_sha`
    is stamped on the row, so the reopened phase builds with that snapshot; None keeps the row's own."""
    p = conn.dialect.placeholder
    lock = " FOR UPDATE" if conn.dialect.name == "postgres" else ""
    with conn.transaction():
        now = store_now(conn)
        found = conn.query_one(f"SELECT {', '.join(PHASE_COLUMNS)} FROM phase_queue WHERE initiative = {p} "
                               f"AND phase = {p}{lock}", (initiative, phase))
        prior = None if found is None else _decode(PHASE_COLUMNS, found)
        verdict = phase_reopen.verdict(prior)
        if verdict != "reopen" or prior is None or dry_run:
            return Reopened(verdict, prior, prior)
        if not _apply(conn, {**phase_reopen.change(prior, by, why), "cartridge_sha": cartridge_sha}, by, now):
            raise RuntimeError(f"the reopen of {initiative}/{phase} matched no row under its own lock")
        return Reopened(verdict, prior, get_row(conn, initiative, phase))


def beat_worker(conn: Connection, name: str, machine_id: str) -> bool:
    """Edge. Beat the worker's own row (`beat_at` only, `store_ddl_0021.BEATS`), so a running worker never looks
    stale to `worker_identity.takeover`. False when the row of `name` is no longer this machine's: another machine
    took it over."""
    p = conn.dialect.placeholder
    with conn.transaction():
        now = store_now(conn)
        return conn.execute(f"UPDATE workers SET beat_at = {p} WHERE name = {p} AND machine_id = {p}",
                            (now, name, machine_id)) == 1


def record_cartridges(conn: Connection, name: str, sha: str) -> bool:
    """Edge. The snapshot worker `name`'s launch builds with, on its own row, for `cox worker status`. False when no
    worker of that name is registered."""
    p = conn.dialect.placeholder
    with conn.transaction():
        return conn.execute(f"UPDATE workers SET cartridge_sha = {p} WHERE name = {p}", (sha, name)) == 1


def list_workers(conn: Connection) -> list[Row]:
    """Edge. Every registered worker, by name."""
    rows = conn.query_all(f"SELECT {', '.join(WORKER_COLUMNS)} FROM workers ORDER BY name")
    return [_decode(WORKER_COLUMNS, r) for r in rows]
