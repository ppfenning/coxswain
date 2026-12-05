"""The phase queue's rules, pure: which phase a worker claims, how long a claim lasts, when a worker must stop, whether
a write still holds its claim, and what a finished run means for its phase.

Nothing here reads a clock or a store. `now` is the store's own time as a stamp (`YYYY-MM-DDTHH:MM:SSZ`, which
compares in order as text), read once by `store_phases` inside the transaction that uses it; a worker's own clock is
only ever compared with itself (`next_step` takes readings of one monotonic clock).

The timings are the operator's: a heartbeat every 10 s, a lease of 60 s, and a worker that has gone 45 s without a
successful heartbeat has stopped what it runs for that claim: it starts stopping early enough (`stop_at`) that the
TERM grace and the KILL wait end by then, and it never starts a heartbeat that could run past that point
(`next_step`). Its clock starts before the claim is taken, so the run is gone 15 s before the lease it was given can
lapse: no phase is run by two workers at once. A lapsed claim is simply
claimable again; there is no sweeper. A phase that has had `MAX_ATTEMPTS` claims is never claimed again: the chair
finishes it as failed (`exhausted`).

The operator may give a worker another lease (`cox worker run --lease-s N`, `Timings.of`), from `MIN_LEASE_S` to
`MAX_LEASE_S`: the heartbeat, the stop time and the lane's margin scale with it, a sixth, three quarters and a quarter
of it, as 10, 45 and 15 are of 60. A claim carries its own lease's length (`lease_until` less `heartbeat_at`), so the
lane reads its margin from the claim row (`margin_of`) and nothing has to pass the length to it.

Every call these timings count on is bounded on the client's side as well as the server's
(`store_dialect.Connection.within`), so a store gone silent costs a heartbeat `HEARTBEAT_CALL_S` and a lane's claim
check `CHECK_CALL_S`, never the minute the kernel would wait. The check's server bounds are tighter still
(`CHECK_SERVER_MS`), so a live store that is busy (a table lock a migration holds) answers it with an error first, and
the lane checks again rather than give up a claim it still holds. The shortest lease is the one whose margin still
holds what follows a good check: the rest of that check, one bounded push, and `SKEW_S` of slack (`lease_problem`).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from harness.fault_text import HARNESS_FAULT_PREFIX

__all__ = [
    "BEAT_LOOP_S",
    "CANDIDATES",
    "CHECK_CALL_S",
    "CHECK_SERVER_MS",
    "DEFAULT_TIMINGS",
    "GAVE_UP",
    "HEARTBEAT_CALL_S",
    "HEARTBEAT_S",
    "KILL_WAIT_S",
    "LANE_MARGIN_S",
    "LANE_SOCKET_S",
    "LANE_STALL_S",
    "LEASE_S",
    "LOST_REFUNDS",
    "MARGIN_FLOOR_S",
    "MAX_ATTEMPTS",
    "MAX_LEASE_S",
    "MIN_LEASE_S",
    "PUSH_BOUND_S",
    "RUN_LOST",
    "SKEW_S",
    "STOP_AFTER_S",
    "STOP_GRACE_S",
    "SmokeSeen",
    "Timings",
    "Verdict",
    "backoff_s",
    "bad_tokens",
    "carry_refunds",
    "choices",
    "claimable",
    "exhausted",
    "fenced",
    "gave_up_alarm",
    "lane_stalled",
    "lane_verdict",
    "lapsed",
    "lease",
    "lease_left",
    "lease_problem",
    "lost_reason",
    "lost_refund",
    "margin_of",
    "meets",
    "next_step",
    "refunds_of",
    "refusal",
    "seconds",
    "smoke_host_fault",
    "stamp_of",
    "stop_at",
    "verdict",
    "with_refunds",
]

HEARTBEAT_S = 10
LEASE_S = 60
STOP_AFTER_S = 45
# The longest one heartbeat call can take, a reconnect included: the worker gives it that long and then shuts its
# socket (`worker_ports.Store`, `store_dialect.Connection.within`, `store_dialect.open_within` for the reconnect); a
# live store answers in a 5 s connect plus 5 s statements.
HEARTBEAT_CALL_S = 10
STOP_GRACE_S = 5  # TERM to KILL, for the launch and the harness alike
KILL_WAIT_S = 2  # KILL to gone
BEAT_LOOP_S = 1  # how often the heartbeat loop looks at its claims
CANDIDATES = 16  # rows one page of a claim reads, in (band, seq) order; it pages on past rows this worker cannot meet
MAX_ATTEMPTS = 3  # claims of one phase before a failure is permanent
# A lane stops itself once its claim's lease has less than this left by the store's clock: its worker has gone the
# 45 s it may go without a heartbeat, so the lane is gone before the lease can lapse and another lane be started.
LANE_MARGIN_S = LEASE_S - STOP_AFTER_S
# A lane rewrites its progress mark every 2 s while it holds its claim; one whose mark has not moved for this long,
# under a worker that is itself alive, is hung (stopped, deadlocked) and is stopped so its phase can be claimed again.
LANE_STALL_S = 90
# A push follows a claim check that found the margin left, so the margin must hold what can pass after the store read
# its clock for that check: the rest of the check (`CHECK_CALL_S`, the fence's own bound on it), one bounded push
# (`lane_rollup.REMOTE_TIMEOUT_S`), and `SKEW_S` for the lane's own scheduling and the store's clock reading. A check a
# busy store answered with an error finds the margin from the last lease it read instead, timed on the lane's own
# monotonic clock from before that read, which can only be earlier than the store's reading.
PUSH_BOUND_S = 8
CHECK_CALL_S = 3
# The check's own statement and lock-wait bound on the server, a second under `CHECK_CALL_S`: a live store holding a
# lock the check waits on (ALTER TABLE, VACUUM FULL, REINDEX) ends it with an error the lane can tell from silence.
CHECK_SERVER_MS = 2_000
SKEW_S = 1
MARGIN_FLOOR_S = CHECK_CALL_S + PUSH_BOUND_S + SKEW_S
MIN_LEASE_S = 4 * MARGIN_FLOOR_S  # 48 s, the shortest lease `lease_problem` accepts: a quarter of it is the floor
MAX_LEASE_S = 600  # the longest: past ten minutes a dead worker's phase would wait too long for anyone to notice
# The lane's other store connections (its row writes, its uploads) find a dead peer within about this
# (`store_dialect.Connection.bound_socket`). Their statements get no client deadline: one may wait on a lock of a live
# store, as before. A store gone silent is found by the fence's bounded check, which then abandons them all.
LANE_SOCKET_S = 10
_BACKOFF_BASE_S = 60
_BACKOFF_CAP_S = 900

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_TOKEN = re.compile(r"[a-z0-9][a-z0-9._-]*(:[a-z0-9._-]+)?")

type Row = Mapping[str, object]


def stamp_of(raw: str) -> str:
    """The store's clock text (`2026-11-20 10:00:00.123456`, or the same with a `T`) as a stamp, to the second."""
    text = raw.strip().replace("T", " ")[:19]
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).strftime(_STAMP)


def _parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)


def seconds(earlier: str, later: str) -> int:
    """The whole seconds from stamp `earlier` to stamp `later` (negative when `later` is the earlier); ValueError when
    either is not a stamp."""
    return int((_parse(later) - _parse(earlier)).total_seconds())


def lease(now: str, ttl_s: int = LEASE_S) -> str:
    """The stamp `ttl_s` seconds after `now`: when a claim taken or renewed at `now` lapses."""
    return (_parse(now) + timedelta(seconds=ttl_s)).strftime(_STAMP)


def backoff_s(attempts: int) -> int:
    """Seconds a retried phase waits before it is claimable again: 60 s after the first attempt, doubling, at most 15 min."""
    return min(_BACKOFF_BASE_S * 2 ** max(attempts - 1, 0), _BACKOFF_CAP_S)


@dataclass(frozen=True)
class Timings:
    """One worker's lease and what follows from it: how often it renews, how long it may go without a good heartbeat
    before its run is gone, and the margin its lanes stop at. The default is the operator's 60 s."""

    lease_s: int = LEASE_S
    heartbeat_s: int = HEARTBEAT_S
    stop_after_s: int = STOP_AFTER_S

    @property
    def margin_s(self) -> int:
        """How much of the lease a lane must still have: once less is left, its worker has gone `stop_after_s`."""
        return self.lease_s - self.stop_after_s

    @classmethod
    def of(cls, lease_s: int) -> Timings:
        """The timings of a `lease_s` lease, scaled as 60 s's are: a heartbeat every sixth, a stop at three quarters."""
        return cls(lease_s, max(lease_s // 6, 1), lease_s - lease_s // 4)


DEFAULT_TIMINGS = Timings()


def lease_problem(lease_s: int) -> str:
    """Why a worker may not run on a `lease_s` lease, or "" when it may: no longer than `MAX_LEASE_S`; its lanes' margin
    must hold the rest of a claim check, one bounded push and the slack (`MARGIN_FLOOR_S`); and a heartbeat sent when
    due must be able to finish, at its client-side bound, before the worker's stop time (`next_step`)."""
    t = Timings.of(lease_s)
    if lease_s > MAX_LEASE_S:
        return f"a {lease_s}s lease is longer than the longest a worker takes ({MAX_LEASE_S}s)"
    if t.margin_s < MARGIN_FLOOR_S:
        return (f"a {lease_s}s lease leaves its lanes a {t.margin_s}s margin, less than a claim check ({CHECK_CALL_S}s), "
                f"one bounded push ({PUSH_BOUND_S}s) and {SKEW_S}s of slack")
    if t.heartbeat_s + HEARTBEAT_CALL_S > stop_at(0.0, t):
        return f"a {lease_s}s lease leaves no time for a heartbeat ({HEARTBEAT_CALL_S}s) before the worker must stop"
    return ""


def lease_left(row: Row | None, worker: str, epoch: int, now: str) -> int | None:
    """Pure. The whole seconds the claim's lease has left at `now` while `worker` holds it at `epoch` (`fenced`), else
    None."""
    if not fenced(row, worker, epoch, now) or row is None:
        return None
    return seconds(now, str(row.get("lease_until")))


def margin_of(row: Row | None) -> int:
    """The margin a lane of this claim stops at: a quarter of the claim's own lease (`lease_until` less `heartbeat_at`,
    both written from one reading of the store's clock), or `LANE_MARGIN_S` when the row does not say one a worker
    accepts (`lease_problem`)."""
    try:
        ttl = seconds(str((row or {}).get("heartbeat_at")), str((row or {}).get("lease_until")))
    except ValueError:
        return LANE_MARGIN_S
    return Timings.of(ttl).margin_s if not lease_problem(ttl) else LANE_MARGIN_S


def stop_at(last_ok: float, timings: Timings = DEFAULT_TIMINGS) -> float:
    """When, on the worker's own monotonic clock, it must start stopping a claim whose last good heartbeat (or, before
    the first, the moment it set out to claim) was `last_ok`: early enough that the TERM grace, the KILL wait and one
    pass of the heartbeat loop all fit before `stop_after_s`, so the run is gone by then, `margin_s` inside the lease."""
    return last_ok + timings.stop_after_s - STOP_GRACE_S - KILL_WAIT_S - BEAT_LOOP_S


Step = Literal["wait", "beat", "stop"]


def next_step(last_ok: float, now: float, due: float, timings: Timings = DEFAULT_TIMINGS) -> Step:
    """What the heartbeat loop does for one claim at `now`: `stop` once `stop_at` has come, or when the heartbeat that
    is due could not finish before it (one call takes up to `HEARTBEAT_CALL_S`); `beat` when one is due and fits;
    else `wait`. Pure: both clocks are the worker's own monotonic clock."""
    deadline = stop_at(last_ok, timings)
    if now >= deadline:
        return "stop"
    if now < due:
        return "wait"
    return "stop" if now + HEARTBEAT_CALL_S > deadline else "beat"


def bad_tokens(tokens: Iterable[str]) -> list[str]:
    """The tokens that are not `name` or `key:value` in lowercase (`docker`, `os:macos`, `repo:app`), sorted."""
    return sorted({t for t in tokens if not _TOKEN.fullmatch(t)})


def meets(requires: Collection[str], capabilities: Collection[str]) -> bool:
    """A worker may run a phase when every requirement is one of its capabilities. No requirement is met by anyone."""
    return set(requires) <= set(capabilities)


def _requires(row: Row) -> list[str]:
    raw = row.get("requires_json")
    return [str(t) for t in raw] if isinstance(raw, list) else []


def _attempts(row: Row) -> int:
    raw = row.get("attempts")
    return raw if isinstance(raw, int) else 0


def _lapsed(row: Row, now: str) -> bool:
    return row.get("state") == "claimed" and str(row.get("lease_until") or "") < now


def lapsed(row: Row, now: str) -> bool:
    """A claimed row whose lease lapsed before `now`: its worker stopped renewing it, and nobody has claimed it since."""
    return _lapsed(row, now)


RUN_LOST = "run lost"  # how the chair's mark on a lapsed claim opens (`lost_reason`)


def lost_reason(row: Row) -> str:
    """The chair's "run lost" mark for a lapsed claim, as the row's reason: whose claim, its epoch, when it lapsed and
    the run it started. The same row always gives the same text, so the mark is written once."""
    run = str(row.get("run_id") or "")
    return (f"{RUN_LOST}: {row.get('claimed_by')}'s claim at epoch {row.get('claim_epoch')} lapsed at "
            f"{row.get('lease_until')}" + (f", leaving run {run}" if run else "") + "; claimable again")


GAVE_UP = "the lane gave its claim up"  # how a retry of a lane that ended lost under a held claim opens its reason
LOST_REFUNDS = 3  # the lost lanes an episode gives back; past them a lost lane counts its attempt (`lost_refund`)
_REFUNDS = re.compile(r" \[lost lanes refunded: (\d+)(, the chair told)?\]$")


def refunds_of(reason: str) -> tuple[int, bool]:
    """Pure. How many lost lanes the phase's episode has had refunded, and whether the chair has told the operator the
    cap was reached, from the tag at the end of the row's reason (`with_refunds`); (0, False) when it carries none. The
    count lives on the row's reason, so a reopen, which writes the chair's own reason, starts the episode at 0."""
    found = _REFUNDS.search(reason)
    return (int(found.group(1)), found.group(2) is not None) if found else (0, False)


def with_refunds(reason: str, refunds: int, told: bool = False) -> str:
    """Pure. `reason` with its refund tag (`refunds_of`) set to `refunds` and `told`; no tag when `refunds` is 0."""
    bare = _REFUNDS.sub("", reason)
    if refunds <= 0:
        return bare
    return f"{bare} [lost lanes refunded: {refunds}{', the chair told' if told else ''}]"


def carry_refunds(prior: str, reason: str) -> str:
    """Pure. A retry's `reason` carrying the refund tag of the claim's `prior` reason, unless it has one of its own: so
    a retry for any other cause (a refused launch) keeps the episode's count."""
    if _REFUNDS.search(reason):
        return reason
    return with_refunds(reason, *refunds_of(prior))


def lost_refund(prior: str, checked: bool) -> bool:
    """Pure. Whether a lane that ended lost while its worker still holds the claim gives the attempt back, from the
    claim's `prior` reason and whether any check of the lane's read its lease (`checked`). A loss at the first check
    counts: the lane never reached the store (a wrong password, a refusing pg_hba, a store at another version), a
    fault that would come back on every retry. A loss after a good check is the store's, not the phase's, and is
    refunded, `LOST_REFUNDS` times an episode; after that it counts too, so a fault that keeps coming back still runs
    the phase out of attempts (`exhausted`), and the chair has told the operator (`gave_up_alarm`)."""
    return checked and refunds_of(prior)[0] < LOST_REFUNDS


def gave_up_alarm(row: Row) -> bool:
    """Pure. A ready row a lost lane gave back whose episode has spent its `LOST_REFUNDS` and whose operator has not
    been told yet: the chair tells once and marks the tag told (`with_refunds`)."""
    reason = str(row.get("reason") or "")
    refunds, told = refunds_of(reason)
    return row.get("state") == "ready" and reason.startswith(GAVE_UP) and refunds >= LOST_REFUNDS and not told


def claimable(row: Row, now: str, max_attempts: int = MAX_ATTEMPTS) -> bool:
    """A `ready` row whose `ready_at` has come (a retried phase waits out its backoff), or a `claimed` one whose lease
    lapsed before `now`: its worker stopped heartbeating. Never one that has had `max_attempts` claims."""
    if _attempts(row) >= max_attempts:
        return False
    if row.get("state") == "ready":
        return str(row.get("ready_at") or "") <= now
    return _lapsed(row, now)


def exhausted(row: Row, now: str, max_attempts: int = MAX_ATTEMPTS) -> bool:
    """A row whose claims ran out while nobody holds it: `max_attempts` claims, and it is ready or its last claim
    lapsed. Its worker kept losing the lease, so no verdict was written; the chair finishes it as failed."""
    return _attempts(row) >= max_attempts and (row.get("state") == "ready" or _lapsed(row, now))


def _order(row: Row) -> tuple[int, int, str, str]:
    band, seq = row.get("band"), row.get("seq")
    return (
        band if isinstance(band, int) else 1, seq if isinstance(seq, int) else 0,
        str(row.get("initiative")), str(row.get("phase")),
    )


def choices(rows: Sequence[Row], capabilities: Collection[str], free: int, now: str) -> list[Row]:
    """The rows this worker may claim, in (band, seq) order: claimable, with every requirement met; none without a
    free lane. The claimer tries them in order and locks one at a time, so a row another worker holds is skipped, not
    waited on, and rows no one here can meet never stand in front of one it can."""
    if free <= 0:
        return []
    return [r for r in sorted(rows, key=_order) if claimable(r, now) and meets(_requires(r), capabilities)]


def fenced(row: Row | None, worker: str, epoch: int, now: str) -> bool:
    """Whether a write by `worker` under `epoch` still holds the claim at `now`: the row is claimed by it, at that
    epoch, and its lease has not lapsed. Every worker write is conditional on exactly this, so a stale worker's write
    matches no row."""
    return (
        row is not None and row.get("state") == "claimed" and row.get("claimed_by") == worker
        and row.get("claim_epoch") == epoch and str(row.get("lease_until") or "") > now
    )


Kind = Literal["ack", "retry", "quarantine"]

_SETTLED_OK = frozenset({"approved", "done", "dropped"})
_OPEN = frozenset({"ready", "in_progress", "todo"})
_STOPPED = frozenset({"quarantined", "blocked"})


@dataclass(frozen=True)
class Verdict:
    """What a finished run means for its phase. `ack` finishes it approved; `retry` releases the claim to be claimed
    again after `wait_s`, and with `refund` gives its attempt back (the run never started through no fault of the
    phase); `quarantine` finishes it with `outcome` quarantined (its tasks stopped) or failed (out of attempts)."""

    kind: Kind
    outcome: str
    reason: str
    wait_s: int = 0
    refund: bool = False


def refusal(reason: str, attempts: int) -> Verdict:
    """A launch the gates refused (the budget, the label guard, a live run of the phase), or a worker told to stop:
    the claim goes back without costing an attempt, after the backoff the attempts before it earned."""
    return Verdict("retry", "", reason, backoff_s(max(attempts - 1, 1)), refund=True)


def verdict(task_states: Sequence[str], attempts: int, launch_error: str = "", max_attempts: int = MAX_ATTEMPTS) -> Verdict:
    """The ack or nack for a phase whose run ended, from its tasks' states after the run and the claims it has had.

    Ack: every task is settled: approved or done (the store records approved only once the review verdict is
    approve), or dropped, so a phase whose tasks were all dropped has nothing left to build. A permanent nack: no
    task is left to build and one stopped (quarantined or held), or the phase has had `max_attempts` claims. Anything
    else is retryable, with backoff; so is a run that failed to start (`launch_error`)."""
    states = set(task_states)
    if not launch_error and states and states <= _SETTLED_OK:
        built = bool(states & {"approved", "done"})
        return Verdict("ack", "approved", "every task of the phase is approved" if built else "every task of the phase was dropped")
    if not launch_error and states & _STOPPED and not states & _OPEN:
        stopped = sorted(states & _STOPPED)
        return Verdict("quarantine", "quarantined", f"no task is left to build and some are {' and '.join(stopped)}")
    why = launch_error or (f"tasks left {', '.join(sorted(states))}" if states else "the phase has no tasks in the store")
    if attempts >= max_attempts:
        return Verdict("quarantine", "failed", f"{attempts} attempt(s), the last: {why}")
    return Verdict("retry", "", why, backoff_s(attempts))


@dataclass(frozen=True)
class SmokeSeen:
    """The phase smoke an ended lane wrote last, as the worker reads it: whether it passed, why not, and how many of
    the phase's smokes at that tip were harness faults, this one included (0 when it is not one)."""

    ok: bool
    reason: str
    faults: int = 0
    host_timeouts: int = 0  # the phase's smokes, any run or tip, on this host with a `timed_out` check; 0 if not one


def smoke_host_fault(smoke: SmokeSeen | None) -> str:
    """Why a failed smoke is this host's fault, not the phase's: its host has now timed out `host_timeouts` smokes of
    the phase, two or more. "" for an ok smoke, no smoke, or fewer."""
    if smoke is None or smoke.ok or smoke.host_timeouts < 2:
        return ""
    return f"the phase smoke timed out {smoke.host_timeouts} times on this machine, the last: {smoke.reason}"


_WHY_KEYS = ("error", "reason", "quarantine", "why")  # where a failed step row's `result_json` says why


_TASK_FAILURE_CHARS = 200  # each unmerged task's failure in a phase's reason: several can share one line


def _cut(line: str) -> str:
    """Pure. `line` cut to `_TASK_FAILURE_CHARS` characters with an ellipsis."""
    return line if len(line) <= _TASK_FAILURE_CHARS else line[:_TASK_FAILURE_CHARS - 1].rstrip() + "…"


def _rolled_up(rows: Sequence[Mapping[str, object]]) -> bool:
    """Pure. Whether `rows` hold a roll-up step that passed: the one place that says a task's run rolled it up."""
    return any(r.get("kind") == "rollup" and r.get("ok") in (1, True) for r in rows)


def _last_failure(rows: Sequence[Mapping[str, object]]) -> tuple[str, str] | None:
    """Pure. A task's last failed step row of `rows` as (kind, why), None with no failed row."""
    failed = [r for r in rows if r.get("ok") not in (1, True)]
    if not failed:
        return None
    last = failed[-1]
    result = last.get("result_json")
    said = next((str(result[k]) for k in _WHY_KEYS if isinstance(result, Mapping) and str(result.get(k) or "").strip()),
                f"it was {last.get('verdict') or 'not recorded'}")
    return str(last.get("kind") or "step"), " ".join(said.split())


def revision_failure(rows: Sequence[Mapping[str, object]]) -> str:
    """Pure. Why the revision task's run did not roll it up, from that run's step rows of it (`kind`, `ok`, `verdict`,
    `result_json`; oldest first): its last failed step, as `its <kind> failed: <why>`; "the lane ended before it was
    built" with no row at all, "the lane ended before it rolled up" with no failed one; "" once a roll-up passed."""
    if _rolled_up(rows):
        return ""
    found = _last_failure(rows)
    if found is None:
        return "the lane ended before it rolled up" if rows else "the lane ended before it was built"
    return f"its {found[0]} failed: {found[1][:400]}"


def task_failure(rows: Sequence[Mapping[str, object]]) -> str:
    """Pure. A task's last failure in one run, from that run's step rows of it (as `revision_failure` reads them):
    `<kind> failed: <why>`, the why cut to `_TASK_FAILURE_CHARS` characters with an ellipsis; "" with no failed row or
    once a roll-up passed, so the phase's reason names the task alone (`lane_verdict`)."""
    found = None if _rolled_up(rows) else _last_failure(rows)
    if found is None:
        return ""
    kind, why = found
    return f"{kind} failed: {_cut(why)}"


def attempt_failure(reasons: Sequence[str]) -> str:
    """Pure. The first line of the latest non-empty attempt reason, cut like `task_failure`; "" with none."""
    said = [r.strip() for r in reasons if r and r.strip()]
    line = " ".join(said[-1].splitlines()[0].split()) if said else ""
    return _cut(line)


_STEP_FAILED = re.compile(r"[\w-]+ failed: ")  # `task_failure`'s `<kind> failed: ` lead


def harness_faulted(failures: Mapping[str, str]) -> tuple[str, ...]:
    """Pure. The tasks, sorted, whose last failure line, after any `<kind> failed: ` lead (`task_failure`), starts
    with `HARNESS_FAULT_PREFIX`: the harness faulted, not the task. The prefix anywhere else in the line is the
    task's own output quoting it, never a fault."""
    def said(why: str) -> str:
        lead = _STEP_FAILED.match(why)
        return why[lead.end():] if lead else why

    return tuple(sorted(t for t, why in failures.items() if said(why).startswith(HARNESS_FAULT_PREFIX)))


def _not_rolled_up(missing: Sequence[str], failures: Mapping[str, str]) -> str:
    """Pure. `tasks not rolled up: ` then each task, with its failure line in parentheses when one is known."""
    said = {t: failures[t].strip() for t in missing if failures.get(t, "").strip()}
    if not said:
        return f"tasks not rolled up: {', '.join(missing)}"
    return "tasks not rolled up: " + "; ".join(f"{t} ({said[t]})" if t in said else t for t in missing)


def lane_verdict(tasks: Collection[str], rolled_up: Collection[str], last_round: tuple[int, str] | None, attempts: int,
                 max_attempts: int = MAX_ATTEMPTS, *, smoke: SmokeSeen | None, reason: str = "",
                 revision: str = "", failures: Mapping[str, str] | None = None,
                 refunds: int = 0, waiting: Collection[str] = ()) -> Verdict:
    """The ack or nack for a phase whose lane ended, from what the store holds for it: the phase's tasks (dropped ones
    left out), the tasks whose roll-up put a commit on the phase branch, its last review round and that round's
    `reason`, and the phase smoke the ended lane wrote, or None when it wrote none (`lane_smoke`).

    The review round decides, as the lane's review loop wrote it (`review_loop`): approve is the ack, quarantine the
    permanent nack, with the round's reason, which the chair hands the phase's tasks for triage. A round of an
    episode that is over (the chair's `reopened` row) decides nothing. A failed smoke means no review:
    - a real failure finishes the phase `failed` at once: a retry would run the same commands on the same tip;
    - a harness fault (a check that could not run) goes back to the queue once, and a second at that tip is `failed`.
    Every other end is retryable with backoff, and after `max_attempts` claims the phase has failed: a phase with
    tasks left, a lane that ended before its smoke ran, and one whose smoke passed but whose review loop did not finish
    (a review that decided nothing, a revision that did not roll up, a lane that stopped). Each such retry counts its
    claim, so a loop that never finishes is bounded; nothing is parked, since the lane reviews its own phase. A last
    round of `revise` whose revision task did not roll up says why (`revision`, `revision_failure`'s), ahead of the
    smoke: the smoke that stood before that round says nothing of why the lane ended. Tasks left name their `failures`;
    a retry whose tasks left all failed by `harness_faulted`, or never started because they were `waiting` on such a
    task, is refunded, up to `LOST_REFUNDS` times. Any other task left, with a failure or without one, spends it.

    No failed smoke is quarantined: the chair reopens a quarantined phase whose tasks are still ready, which would
    run the same smoke on the same tip without bound; `failed` stays finished, for the operator."""
    if last_round is not None and last_round[1] == "approve":
        return Verdict("ack", "approved", f"the phase review approved it in round {last_round[0]}")
    if last_round is not None and last_round[1] == "quarantine":
        return Verdict("quarantine", "quarantined", f"the phase review quarantined it in round {last_round[0]}"
                                                    + (f": {reason}" if reason else ""))
    missing = sorted(set(tasks) - set(rolled_up))
    if last_round is not None and last_round[1] == "revise" and revision and not missing:
        why = f"review round {last_round[0]} asked for a revision, which did not roll up: {revision}"
        return Verdict("quarantine", "failed", f"{attempts} attempt(s), the last: {why}") if attempts >= max_attempts \
            else Verdict("retry", "", why, backoff_s(attempts))
    if tasks and not missing and smoke is not None and smoke.ok:
        why = "every task rolled up and the smoke passed, but the lane ended before its review finished the phase"
        return Verdict("quarantine", "failed", f"{attempts} attempt(s), the last: {why}") if attempts >= max_attempts \
            else Verdict("retry", "", why, backoff_s(attempts))
    if tasks and not missing and smoke is not None and not smoke.faults:
        return Verdict("quarantine", "failed", smoke.reason)
    if tasks and not missing and smoke is not None and smoke.faults > 1:
        return Verdict("quarantine", "failed", f"the phase smoke could not run {smoke.faults} times at this tip, "
                                               f"the last: {smoke.reason}")
    if tasks and not missing:
        why = smoke.reason if smoke is not None else "every task rolled up, but the lane ended before the phase smoke ran"
    else:
        why = _not_rolled_up(missing, failures or {}) if tasks else "the phase has no tasks in the store"
        # The four phases that once spent their attempts on "tasks not rolled up" (2026-12-02) were not harness
        # faults, so they still spend them here. Their failing step rows, as the store holds them:
        # - tests-that-redirect-home-also-clear-xdg-and-uv/p1-b, runs p1-b-1..3, task/...-drop-per-test-xdg-clearing-
        #   in-install-cli-tests/build: ok 0, {"error": "node 'build' patch_empty: the scratch tree has no changes to
        #   show for it"}
        # - re-grounded-quarantine-sticks-the-chair-reopens/stick, runs stick-1..3, task/...-worker-reopen-force/build:
        #   the same patch_empty row
        # - approved-phase-that-adds-nothing-merges-as-a-no/unstick, run unstick-1, task/...-noop-phase-merge/handoff:
        #   ok 0, incomplete, {"missing": ["No passing run of smoke/test_lander_noop_phase.py. ..."]}; runs unstick-2
        #   and -3 end on a passing build row ("files_touched": []) and write no failing row at all
        # - failed-phase-smoke-names-its-failing-tests-re/p1-named, runs p1-named-1..5, task/...-smoke-row-names-
        #   failures/checks: ok 0, "FAILED tests/test_check_levels.py::test_this_repositorys_file_names_the_three_levels"
        # None wrote an attempt row. The common cause of p1-b and stick is a build that needed no change; main settles
        # it since #1372, not here. Only a line `harness_faulted` reads refunds, and a task without one only when it
        # was waiting on such a task.
        failed = {t for t in missing if t not in waiting or (failures or {}).get(t, "").strip()}
        faulted = failed & set(harness_faulted(failures or {}))
        if faulted and refunds < LOST_REFUNDS and failed <= faulted:
            return refusal(with_refunds(why, refunds + 1), attempts)
    if attempts >= max_attempts:
        return Verdict("quarantine", "failed", f"{attempts} attempt(s), the last: {why}")
    return Verdict("retry", "", why, backoff_s(attempts))


def lane_stalled(seen: tuple[str, float] | None, mark: str, now: float, limit_s: float = LANE_STALL_S) -> tuple[tuple[str, float], bool]:
    """Pure. Follow a lane's progress mark: `seen` is the mark last read and when it last changed (None before the
    first read), `mark` what it reads now ("" while there is none), `now` the worker's own monotonic clock. The new
    `seen`, and whether the mark has stood still for `limit_s`: a lane that never wrote one counts from the first read."""
    if seen is None or seen[0] != mark:
        return (mark, now), False
    return seen, now - seen[1] >= limit_s
