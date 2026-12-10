"""The phase lane: one claimed phase, its tasks built in parallel, each rolled up onto the phase branch as it passes.

A worker claims a phase (`store_phases.claim_next`) and starts this lane under the claim's epoch (`shell.py phase-lane
--lane-worker W --claim-epoch E`, through `cox route launch epic --lane-worker`). The lane:

1. checks it still holds the claim, and keeps checking on a thread of its own (`Fence`) on a connection of its own;
2. reads where the phase branch stands on origin (`lane_rollup.fetch`) and what it already holds (`lane_progress.read`
   of the `Cox-*` trailers): git is the authority for what is built, so a lane that claims after another finds the
   tasks already rolled up and builds only the rest; a roll-up whose step row was lost is written again;
3. with tasks missing it builds them (`lane_progress.resume_plan`); a phase with every task rolled up goes straight
   to the review loop (7);
4. starts each task once everything it needs inside the phase has rolled up (`lane_plan.next_tasks`), up to its share
   of the machine's threads (`lane_plan.threads`), each in a worktree of its own cut from the phase tip at that moment;
5. per task: the lifecycle graph in build-only mode (plan, build, handoff; never a review, which is the phase's), its
   builder reading a tree at the task's base, never the shared checkout's own HEAD (`builder_runner`), then
   the cheap checks in the task's worktree (the cartridge's and `.agent-checks`' task checks, narrowed to what the
   change touches: unit tests, lint, the privacy check), with the task's own verification commands. A task an earlier
   attempt of this episode refused (its handoff found evidence missing, or its checks failed) is built with the reasons
   in its ticket body (`lane_feedback`, from `store_phases.task_attempt_rows`), since a build-only run has no fix loop;
6. the roll-up, in order: the checks passed, their artifacts uploaded, the `checks` step row written; the phase's local
   lock taken; a task the tip's trailers already carry (a stale lane landed it) adopted instead of applied twice; the
   change applied cleanly onto the phase tip and committed with the trailers; the claim checked again; pushed; the
   claim checked once more; the `rollup` step row written with the commit. A change that does not apply cleanly goes
   to the local merge agent (`lane_merge`, L5), still under the lock: merged, keeping every line each side added, and
   checked and passing for each side (its cheap checks, at least one, and its `verify` commands), it is the task's one
   commit, with `Cox-Merged-With`; else the task is built again on the new tip. Either way a `collision` row names the
   tasks and the files. A push that does not land is reconciled, not taken for a lost claim
   (`lane_rollup.next_move`): the claim is checked and origin fetched; a commit of this task another lane landed is
   adopted (and any roll-up row it left out written), a branch that moved has the change re-applied onto it, a push
   that failed to arrive is tried again; past three tries only that task fails.
7. once every task has rolled up, the review loop (`_review_phase`, L6), whose rules are `review_loop.next`'s: the
   phase smoke at the tip (`_smoke`, `lane_smoke`: the `level` gate, the cartridge's `level_checks` and
   `.agent-checks`' `# level: phase` section, run once in the phase worktree, never in a task's, one `smoke` row for
   the round it precedes); then one review of the whole branch against its base (`phase-review`, `_review`), whose
   `review`, `adversary` and `arbitration` rows and the round itself (`review_rounds`) are written in one fenced
   write; on `revise`, the one revision task the round asked for (`review_loop.revision_task`), built, checked and
   rolled up like any task as the round's revision commit (`Cox-Kind: revision`, `Cox-Round`), then the smoke again
   at the new tip and the next round; until a round approves or quarantines the phase, or the revision budget (three
   rounds an episode, and the phase's `budget_usd` when it has one) is spent, which is a quarantine. Only the current
   episode's rounds count: a reopened phase never finishes on the last episode's verdict. The worker finishes the
   claim on the round (`phase_pick.lane_verdict`). A failed smoke that is not a harness fault is evidence for the
   review (`lane_smoke.Smoke.reviewable`), and a review that approves over it is written as a quarantine
   (`review_loop.recorded`); a reviewable smoke whose round never decided goes back to the queue within the attempt
   cap. A harness fault writes no review, and the worker retries it once. A review that decided nothing (a node
   failed, both reviewers abstained) writes no round, and the next claim reviews again.

**What is fenced, and what is left.** Every step row is written only while the claim is held, by the store's clock
(`store_phases.put_steps_fenced`: one transaction, under a share lock on the claim row), so a lane that lost its claim
writes no row, ever. The lane stops itself, its agents and checks with it (their process groups), once its claim is
lost or its lease is within its margin of lapsing (`phase_pick.margin_of`: a quarter of the claim's own lease, 15 s of
the default 60 s): by then its worker has gone the 45 s it may go without a heartbeat. A lane still running
`LOST_EXIT_S` after that (a child deaf to TERM, a model call that never returns) kills its children and exits
(`run_lane`), so no lane runs on with nobody's claim under it. A push follows a claim check
that found at least that margin and is bounded to `lane_rollup.REMOTE_TIMEOUT_S` (8 s), and the margin holds that
check's own bound (`phase_pick.CHECK_CALL_S`) and that push with slack to spare (`phase_pick.MARGIN_FLOOR_S`), so a
lane that keeps running cannot push once its lease has lapsed. The fence's check is bounded on the client's side
(`store_dialect.Connection.within`), and a second tighter on the server's (`phase_pick.CHECK_SERVER_MS`), so a store
gone silent, its sockets open and nothing coming back, loses the claim at the next check rather than holding the lane
past its lease, while a live store busy with a lock the check waits on (a migration's ALTER TABLE) answers with an
error, and the lane checks again on the lease it last read (`Fence`). What no check
can close is a lane frozen (stopped, swapped out, its machine suspended) between its last check and the moment git
sends the refs: it may wake after another lane holds the claim. Then the push is a plain fast-forward: if the new
holder pushed first it is refused; if not, it lands one commit, which is a whole roll-up of a task built on the phase
tip and carries its trailers, and the new holder adopts it (above) rather than building it twice. The stale lane
writes no row for it (the check after the push fails), and the bound on the push means a wake long after the check
kills a push still in flight. So the most a stale lane can do is land, once, a commit the phase would have had anyway.

On one machine the worker also stops any older lane of the phase before it starts a new one, and stops a lane whose
progress mark (`runs/<run>.lane-beat`, rewritten by the fence's thread after each good check) stops moving, so a lane
frozen under a live worker cannot hold its phase forever. The lane takes no `leases` row (the claim is its lease),
opens the store through `store_scoped.open_scoped` as the worker's scoped role, and never writes `work_items`, the
initiative branch or the landing record; the chair turns the roll-ups into approved tasks when the phase is approved,
and quarantines the phase's open tasks with the round's reason when it is quarantined (`chair_phase_queue`).

**The initiative review (D2).** A claimed `initiative_review` row (`initiative_review.KIND`, under the reserved phase
`initiative_review.QUEUE_PHASE`) runs `_run_initiative` instead: the initiative branch as origin holds it, reviewed as
a whole against its parent, in a worktree at its tip, by the same loop's rules (`initiative_review.next_step`, which is
`review_loop.next` with no smoke before a round), every round and step row the initiative's own (phase ''). A `revise`
ends the lane: its revision is a phase of its own, which the chair writes and another claim builds; once it has merged
the chair queues the review again. On `approve`, the full suite (`_suite`: the `ticket` gate, with the tip's own
`# level: initiative` section) runs once at the tip and one `suite` row records it, which the lander's pull-request
gate reads (`lander_review.pr_gate`). The lane never writes the initiative branch.

The rules are pure (`lane_plan`, `lane_progress`, `review_loop`, `initiative_review`, `lane_rollup.message`, and the
helpers here marked pure); the rest is the edge.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import signal
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, cast

from graphs._contract import ContractViolation
from graphs.delivery.review_fat import not_carried
from harness import (
    initiative_review,
    initiative_smoke,
    lane_feedback,
    lane_merge,
    lane_plan,
    lane_progress,
    lane_rollup,
    lane_smoke,
    phase_pick,
    repo_cache,
    review_loop,
    smoke_proof,
    store_phases,
)
from harness.artifacts import mark_missing, scrub_tails, step_artifacts, tail_secrets
from harness.check_gate import repo_gate_lock, tree_gate_checks
from harness.checks import run_checks
from harness.conflict_markers import rectify_note
from harness.digest import build_digest
from harness.epic_branches import LIFECYCLE, PhaseRunner, checks_env
from harness.epic_build import (
    LANE_BASE_VAR,
    build_task,
    drop_lane,
    lifecycle_invocation,
    settle_pool,
    task_checks,
    verify_of,
)
from harness.epic_context import Ctx, git_in, git_raw
from harness.epic_fat_followup import file_phase_fat_follow_up
from harness.epic_types import as_list, as_mapping
from harness.handoff import plan_context
from harness.lane_workers import LANE_CAPACITY_VAR
from harness.rulings import is_revision_phase, review_rulings
from harness.store_dialect import Connection, JsonObject, StoreDeadline, open_within
from harness.store_steps import phase_review_rows, round_row, step_key, step_row, steps_of_result, with_checks
from harness.store_types import StepRow
from harness.worktree import clone_worktree, link_venv, remove_worktree
from runner.claude_scratch import files_touched_from_patch
from runner.protocol import LimitStop, RunnerError

__all__ = [
    "EXIT_BUILT",
    "EXIT_FAILED",
    "EXIT_LOST",
    "LOST_EXIT_S",
    "PHASE_REVIEW",
    "Fence",
    "LaneClaim",
    "LostWatch",
    "TaskCtx",
    "base_candidates",
    "beat_path",
    "exit_code",
    "lane_url",
    "lanes_of",
    "lost_overdue",
    "lost_path",
    "missing_rollups",
    "phase_tasks",
    "review_args",
    "run_lane",
    "smoke_due",
    "task_dag",
    "terminate_groups",
    "threads_for",
    "write_beat",
    "write_lost",
]

EXIT_BUILT = 0  # every task rolled up, or nothing was left to build
EXIT_FAILED = 1  # a task failed, or the lane could not start
EXIT_LOST = 5  # the claim was lost: nothing more was written or pushed (3 and 4 are the epic's paused and awaiting-land)
WATCH_S = 2.0  # how often the fence reads the claim
# How long a lane that lost its claim may take to wind down (its children TERMed, its threads ending) before it kills
# them and exits there and then (`lost_overdue`): a child that ignores TERM, or a model call that never returns, must
# not keep a lane running with nobody's claim under it.
LOST_EXIT_S = 30.0
PHASE_REVIEW = "phase-review"  # the graph a review round runs (`graphs.delivery.phase_review`)
_SKIPPED = frozenset({"dropped", "done"})


# -- pure ------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class LaneClaim:
    """The claim this lane runs under: whose it is and the epoch every write of it carries."""

    initiative: str
    phase: str
    worker: str
    epoch: int


def phase_tasks(items: Sequence[Mapping[str, Any]], phase: str) -> list[Mapping[str, Any]]:
    """Pure. The phase's tasks the lane builds, by id: every task of the phase not dropped or done."""
    return sorted((i for i in items if str(i.get("phase") or "") == phase and str(i.get("state") or "") not in _SKIPPED),
                  key=lambda i: str(i["id"]))


def task_dag(tasks: Sequence[Mapping[str, Any]]) -> dict[str, tuple[str, ...]]:
    """Pure. Each task's needs, as `lane_plan` reads them."""
    return {str(t["id"]): tuple(str(n) for n in t.get("needs") or []) for t in tasks}


def base_candidates(row_base: str, record_branch: str, initiative: str, fallback: str) -> list[str]:
    """Pure. The branches a phase branch is cut from, first found on origin wins: the queue row's `base_ref`, the
    initiative's branch from its landing record, `init/<initiative>`, then the launch's base (`origin/<target>`). The
    lane only reads them; the initiative branch is the lander's."""
    names = [b.removeprefix("origin/") for b in (row_base, record_branch, f"init/{initiative}", fallback) if b]
    return list(dict.fromkeys(names))


def lane_url(owner_url: str, role: str, password: str, worker_url: Callable[[str, str, str], str]) -> tuple[str, str]:
    """Pure. The store URL the lane writes through, and who it writes as: the worker's scoped role when the unit's
    environment names one with its password, else the URL it was given (a store with no worker role yet)."""
    if role and password and owner_url.startswith(("postgresql", "postgres")):
        return worker_url(owner_url, role, password), role
    return owner_url, "the profile's store user"


def exit_code(lost: bool, failed: Sequence[str], smoke_passed: bool = True) -> int:
    """Pure. The lane's exit: lost beats failed (a task, or the review loop: a smoke, a review that decided nothing, a
    revision that did not roll up) beats built (the loop reached a round that finished the phase)."""
    return EXIT_LOST if lost else EXIT_FAILED if failed or not smoke_passed else EXIT_BUILT


def lost_overdue(lost_at: float | None, now: float, grace_s: float = LOST_EXIT_S) -> bool:
    """Pure. Whether a lane that lost its claim at `lost_at` (its own monotonic clock; None while it holds it) has had
    its `grace_s` to wind down, and so kills its children and exits now."""
    return lost_at is not None and now - lost_at >= grace_s


def smoke_due(failed: Mapping[str, str], stopping: bool) -> bool:
    """Pure. Whether the lane runs the phase smoke: every task rolled up (none failed) and the lane is not stopping."""
    return not failed and not stopping


def review_args(lane_run: str, date: str, cartridge: Mapping[str, Any], claim: LaneClaim, number: int, goal: str,
                tasks: Sequence[str], patch: str, smoke: Mapping[str, object],
                held: Sequence[review_loop.Round], rulings: str = "", fat_left: Sequence[str] = (),
                smoke_rows: Sequence[Mapping[str, object]] = ()) -> dict[str, Any]:
    """Pure. The `phase-review` graph's arguments for review round `number`: its graph run (`<run>:<phase>-review-N`,
    the task its model calls are recorded under), the phase's goal and tasks, the branch's diff against its base, the
    smoke at the tip, what the episode's earlier rounds said, and the rulings block (`rulings.review_rulings`) when
    there is one: the initiative rounds' ordered edits and the operator's rulings. The initiative review's claim
    (`initiative_review.QUEUE_PHASE`) reviews the whole initiative: its run is `<run>:initiative-review-N`, and
    `fat_left` names the fat its phases were approved with at their round cap, and `smoke_rows` (the initiative's
    only) holds one {path, status, failing_ids, source} row per smoke file it changed, read at the tip it judges."""
    return {
        "run_id": f"{lane_run}:{claim.phase}-review-{number}", "date": date, "cartridge": cartridge,
        "initiative": claim.initiative, "phase": claim.phase, "round": number, "goal": goal, "tasks": list(tasks),
        "patch": patch, "smoke": dict(smoke),
        "previous": [{"round": r.number, "verdict": r.verdict, "reason": r.reason,
                      "ordered": review_loop.ordered_of(r.revision)} for r in held],
        **({"scope": "initiative"} if claim.phase == initiative_review.QUEUE_PHASE else {}),
        **({"rulings": rulings} if rulings else {}),
        **({"fat_left": list(fat_left)} if fat_left else {}),
        **({"smoke_rows": [dict(r) for r in smoke_rows]} if claim.phase == initiative_review.QUEUE_PHASE else {}),
    }


def rulings_for(conn: Connection, claim: LaneClaim, items: Mapping[str, Mapping[str, Any]]) -> str:
    """Edge. The rulings block for the claim's review. A revision phase (`revise-N`, `fix-N`) gets the initiative
    review's stored rounds, every episode, read under the initiative's own phase (`initiative_review.ROUNDS_PHASE`),
    and the operator rulings in the items' notes; the initiative review gets those rulings alone. An ordinary phase
    reads nothing and gets ''."""
    whole = claim.phase == initiative_review.QUEUE_PHASE
    if not whole and not is_revision_phase(claim.phase):
        return ""
    rounds = [] if whole else [
        {"round": r.number, "revision": r.revision}
        for r in review_loop.rounds_of(store_phases.review_rounds(conn, claim.initiative, initiative_review.ROUNDS_PHASE))
    ]
    return review_rulings(claim.phase, whole, rounds, items.values())


def initiative_tasks(items: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Pure. Every task of the initiative that has a phase and is not dropped, by id: the initiative review's tasks, and
    the notes a revision phase's review reads the operator's rulings from (the task being reworked is in another phase)."""
    return sorted((i for i in items if str(i.get("phase") or "") and str(i.get("state") or "") != "dropped"),
                  key=lambda i: str(i["id"]))


def missing_rollups(done: Mapping[str, str], stored: Sequence[Mapping[str, object]], phase: str) -> dict[str, str]:
    """Pure. The tasks git shows rolled up whose roll-up commit has no `rollup` step row in any run: a lane that died
    between its push and its row. The lane claiming next writes those rows."""
    have = {(str(r.get("task_id")), str(r.get("subject_sha"))) for r in stored if r.get("phase") == phase}
    return {task: sha for task, sha in sorted(done.items()) if (task, sha) not in have}


@dataclass(frozen=True)
class TaskCtx(Ctx):
    """The run's context for one task: its "phase branch" is the phase tip the task was cut from, so the epic's task
    build (`epic_build.build_task`) cuts the worktree there, diffs its checks against it, and names it to the lane's
    checks as their base (`COX_LANE_BASE`)."""

    base_ref: str = ""

    def phase_branch(self, phase: str) -> str:
        return self.base_ref

    @classmethod
    def of(cls, ctx: Ctx, base_ref: str) -> TaskCtx:
        return cls(**{f.name: getattr(ctx, f.name) for f in fields(Ctx)}, base_ref=base_ref)


# -- the edges -------------------------------------------------------------------------------------------------------

class Fence:
    """Edge. The claim as the lane sees it. A thread of its own reads the claim row every `WATCH_S` on a connection
    of its own; once the claim is gone, or its lease is within its margin of lapsing, `lost` is set and `on_lost` runs
    once (it stops the lane's agents and checks). Any part of the lane may also `lose` it, when a fenced write was
    refused or the branch moved under it.

    The check tells a busy store from a silent one. Its connection's statements and lock waits are bounded on the
    server (`phase_pick.CHECK_SERVER_MS`) a second under the client's bound on the whole check, open included
    (`phase_pick.CHECK_CALL_S`, `Connection.within`, `open_within`). Its reads wait on a table lock that blocks them
    (ACCESS EXCLUSIVE: a migration's ALTER TABLE, a VACUUM FULL, a REINDEX), so such a store answers with the server's
    error, and an error is "busy, check again": the claim is held as long as the lease the last good check read,
    timed on the lane's own monotonic clock from before that read, still has more than its margin left. Only two
    things lose it: that estimate reaching the margin (or there being none yet, on the first check), and a check the
    store does not answer within the client's bound (a store gone silent). That one first runs `on_silent`, which
    abandons the lane's other connections, so a write blocked on the silent store fails at once rather than holding
    the lane past its lease."""

    def __init__(self, open_conn: Callable[[], Connection], claim: LaneClaim, log: Callable[[str], None],
                 on_lost: Callable[[], None], beat: Callable[[int], None] = lambda _n: None,
                 watch_s: float = WATCH_S, still_lost: Callable[[], None] | None = None,
                 on_silent: Callable[[str], None] = lambda _why: None,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._open, self._claim, self._log, self._on_lost, self._beat = open_conn, claim, log, on_lost, beat
        self._watch_s = watch_s
        self._still_lost = still_lost or on_lost
        self._on_silent = on_silent
        self._monotonic = monotonic
        self._conn: Connection | None = None
        self._lock = threading.Lock()
        self._halt = threading.Event()
        # The last good check: when it set out (this process's monotonic clock), the lease's seconds left and margin.
        self._seen: tuple[float, int, int] | None = None
        self.lost = threading.Event()
        self.why = ""
        self.lost_at: float | None = None  # this process's monotonic clock when the claim was lost
        self._thread: threading.Thread | None = None

    def _bounded(self) -> Connection:
        conn = self._open()
        try:
            return conn.server_bounds(phase_pick.CHECK_SERVER_MS, phase_pick.CHECK_SERVER_MS)
        except BaseException:
            conn.close()
            raise

    def check(self) -> bool:
        """Read the claim now; True while it is held with the margin left, or the store is busy and the last lease
        read still has the margin left by this process's clock. Sets `lost` when neither."""
        if self.lost.is_set():
            return False
        c = self._claim
        try:
            with self._lock:  # another thread's check first: this one's bound starts once it has the connection
                started = self._monotonic()
                if self._conn is None:
                    self._conn = open_within(self._bounded, phase_pick.CHECK_CALL_S)
                with self._conn.within(phase_pick.CHECK_CALL_S - (self._monotonic() - started)):
                    seen = store_phases.lease_left(self._conn, c.initiative, c.phase, c.worker, c.epoch)
        except StoreDeadline as exc:  # the store went silent: nothing else of the lane's will hear back
            why = f"the claim could not be read: StoreDeadline: {' '.join(str(exc).split())[:200]}"
            self._on_silent(why)
            self.lose(why)
            return False
        except Exception as exc:  # a live store's error (a lock wait or statement it cut short, a restart): busy
            self._drop_broken()
            return self._busy(f"{type(exc).__name__}: {' '.join(str(exc).split())[:200]}")
        if seen is None or seen[0] <= seen[1]:
            self.lose(f"the claim at epoch {c.epoch} is no longer {c.worker}'s, or its lease is about to lapse")
            return False
        self._seen = (started, *seen)
        return True

    def _drop_broken(self) -> None:
        with self._lock:
            if self._conn is not None and self._conn.broken:
                with contextlib.suppress(Exception):
                    self._conn.close()
                self._conn = None

    def _busy(self, error: str) -> bool:
        """A check the store answered with an error: held while the last lease read has more than its margin left."""
        if self._seen is None:
            self.lose(f"the claim could not be read ({error}), and no earlier check read its lease")
            return False
        at, left, margin = self._seen
        remaining = at + left - self._monotonic()
        if remaining <= margin:
            self.lose(f"the claim could not be read ({error}), and the lease read last has {max(remaining, 0):.0f}s "
                      f"left, within its {margin}s margin")
            return False
        self._log(f"lane: the store is busy ({error}); the lease read last has {remaining:.0f}s left; checking again")
        return True

    @property
    def checked(self) -> bool:
        """Whether any check read the claim's lease: a lane lost before one did never reached the store, and the worker
        counts its attempt (`phase_pick.lost_refund`)."""
        return self._seen is not None

    def lose(self, why: str) -> None:
        with self._lock:
            if self.lost.is_set():
                return
            self.why = why
            self.lost_at = self._monotonic()
            self.lost.set()
        self._log(f"lane: stopping: {why}")
        self._on_lost()

    def start(self) -> None:
        """The watch thread: a claim check every `WATCH_S`, and after each good one the progress mark the worker
        watches (`beat`), so a lane that stops checking stops marking too. Once the claim is lost it runs `still_lost`
        every `WATCH_S` until the lane is done, so a check or build a task thread started after the loss is stopped
        too rather than run on with nobody left to stop it. `still_lost` stops only those (the children that lead a
        group of their own, `terminate_groups(..., groups_only=True)`), never a task thread's cleanup in the shared
        checkout, which must finish; it is `on_lost` when not given."""

        def loop() -> None:
            count = 0
            while True:
                count += 1
                try:
                    self._beat(count)
                except OSError as exc:  # a mark that cannot be written ages, and the worker stops the lane: say why
                    self._log(f"lane: the progress mark could not be written: {exc}")
                if self._halt.wait(self._watch_s):
                    return
                if not self.check():
                    break
            while not self._halt.wait(self._watch_s):
                self._still_lost()

        self._thread = threading.Thread(target=loop, name="lane-fence", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


@dataclass
class Lane:
    """Edge. One run of the lane: the run's context, the claim, the store connection its writes go through (under
    one lock, since the task threads share it), the fence, and the phase worktree the roll-ups are committed in."""

    ctx: Ctx
    claim: LaneClaim
    conn: Connection
    fence: Fence
    phase_worktree: Path
    branch: str
    base_sha: str
    items: Mapping[str, Mapping[str, Any]]
    log: Callable[[str], None]
    open_conn: Callable[[], Connection]
    store_lock: threading.Lock = field(default_factory=threading.Lock)
    # Uploads go through a connection of their own, so a slow bucket never holds the row writes a roll-up waits on.
    # `open_conn` opens it (`run_lane`'s tracked open), so a store found silent abandons it even while it is opening.
    artifacts_lock: threading.Lock = field(default_factory=threading.Lock)
    artifacts_conn: Connection | None = None
    handoffs: dict[str, Mapping[str, Any]] = field(default_factory=dict[str, Mapping[str, Any]])
    halted: threading.Event = field(default_factory=threading.Event)
    # The shared checkout's context, when the lane rolls up in a clone of its own (`_own_clone`). Its git directory
    # holds the phase's local lock, still one file for every lane of the phase on this machine, and the tasks build in
    # it as before, so the warm pool and its synced venvs keep serving them.
    shared: Ctx | None = None
    goal: str = ""  # the phase's goal, which its review judges against (`epic_context.phase_goal`)
    budget: float = 0.0  # the phase row's `budget_usd`: what its revisions may spend in an episode, 0 for no limit
    # The phase its phase-level rows and review rounds are written under: the claim's, except the initiative review's,
    # which are the initiative's own (`initiative_review.rounds_phase`: phase '').
    rows_phase: str | None = None
    # Every task of the initiative (`initiative_tasks`), where `items` holds only the phase's own: a revision phase's
    # review reads the operator's rulings from the notes of the tasks it reworks. Empty where `items` is already that.
    initiative_items: Mapping[str, Mapping[str, Any]] = field(default_factory=dict[str, Mapping[str, Any]])

    @property
    def scope(self) -> str:
        return self.claim.phase if self.rows_phase is None else self.rows_phase

    def now(self) -> str:
        with self.store_lock:
            return store_phases.store_now(self.conn)

    def put(self, rows: Sequence[StepRow], result: Mapping[str, object] | None = None,
            rounds: Sequence[Mapping[str, object]] = ()) -> bool:
        """Upload the rows' artifacts (never raises), then write the rows, and any review `rounds` with them, fenced.
        False, and the fence lost, when the store refused them: the claim is gone. Nothing at all once the lane is
        stopping for a lost claim, even while the lease has not yet lapsed: the lane gave the claim up, so its rows
        are no longer its to write."""
        c = self.claim
        if self.fence.lost.is_set():
            return False
        listed = tuple(rows)
        if result is not None and rows and self.ctx.artifacts is not None:
            with self.artifacts_lock:
                try:
                    if self.artifacts_conn is None:
                        self.artifacts_conn = self.open_conn()
                    listed = step_artifacts(self.ctx.artifacts, self.artifacts_conn, rows, result,
                                            runs_dir=self.ctx.runs_dir, run_id=self.ctx.run_id, phase=c.phase,
                                            task=rows[0]["task_id"])
                except Exception as exc:  # the rows are still written, marked, as every failed upload's are
                    listed = tuple(mark_missing(r, f"{type(exc).__name__}: {exc}"[:500]) for r in rows)
        # Every path, uploaded or not: no check's kept output reaches the store unscrubbed. Scrubbing is idempotent,
        # so a row `step_artifacts` already scrubbed comes through as it was.
        secrets = tail_secrets(self.ctx.artifacts)
        listed = tuple(scrub_tails(r, secrets) for r in listed)
        with self.store_lock:
            written = store_phases.put_steps_fenced(self.conn, listed, c.worker, c.epoch, rounds, claimed=c.phase)
        if not written:
            self.fence.lose("a step row was refused: the claim is gone")
        return written

    def row(self, task: str, kind: str, ok: bool, verdict: str, result: JsonObject, started: str,
            sha: str = "", ident: str = "") -> StepRow:
        """A task step row of this run; `ident` keys a step the task runs a second time (a rebuild) apart."""
        c = self.claim
        return step_row(run_id=self.ctx.run_id, step=step_key("task", ident or task, kind, 0), initiative=c.initiative,
                        phase=c.phase, task_id=task, kind=kind, round_=0, ok=ok, verdict=verdict, result=result,
                        finished_at="", started_at=started, subject_sha=sha, worker=c.worker, claim_epoch=c.epoch)

    def stopping(self) -> bool:
        return self.fence.lost.is_set() or self.halted.is_set()

    def close(self) -> None:
        with self.artifacts_lock:
            if self.artifacts_conn is not None:
                self.artifacts_conn.close()
                self.artifacts_conn = None


def _rows_of(lane: Lane, result: Mapping[str, object], task: str, started: str, ident: str = "") -> tuple[StepRow, ...]:
    c = lane.claim
    rows = steps_of_result(result, run_id=lane.ctx.run_id, initiative=c.initiative, phase=c.phase, task=task, at="",
                           claim_epoch=c.epoch, worker=c.worker)
    return tuple(cast(StepRow, {**r, **({"step": step_key("task", ident, r["kind"], r["round"])} if ident else {}),
                                "started_at": started}) for r in rows)


# Lines a git patch carries for a change that has no `---`/`+++` header: a rename or copy, a mode change, a binary diff.
_HEADERLESS_CHANGES = ("rename from ", "rename to ", "copy from ", "copy to ", "old mode ", "new mode ", "new file mode ",
                       "deleted file mode ", "Binary files ", "GIT binary patch")


def empty_build_failure(task: str, build: Mapping[str, object]) -> str | None:
    """Pure. One `patch_empty` line for `task` when its build names no file in `files_touched` and its patch changes
    none: no `---`/`+++` header (`files_touched_from_patch`) and no rename, copy, mode or binary line. Else None."""
    patch = str(build.get("patch") or "")
    if as_list(build.get("files_touched")) or files_touched_from_patch(patch):
        return None
    if any(line.startswith(_HEADERLESS_CHANGES) for line in patch.splitlines()):
        return None
    return f"{task}: patch_empty: the build passed with no files touched"


def with_build_error(rows: Sequence[StepRow], line: str) -> tuple[StepRow, ...]:
    """Pure. `rows` with the `build` row failed and its result carrying `line` as its error, so a passing build that
    changed nothing leaves the task's own failure line in the store. Every other row is kept as it is."""
    return tuple(
        cast(StepRow, {**r, "ok": 0, "verdict": "failed", "result_json": {**r["result_json"], "error": line[:500]}})
        if r["kind"] == "build" else r
        for r in rows
    )


def _build(lane: Lane, task: str, base: str, ident: str = "") -> tuple[Mapping[str, object] | None, str, str, TaskCtx]:
    """Edge. The task's build-only lifecycle run, with its plan and build rows written: (result, why not, start). A
    rebuild after a collision passes `ident` (`<task>-rebuild`), which keys its graph run and its rows. The builder
    reads a worktree of the checkout the task builds in, detached at `base` (`builder_runner`), for the run only."""
    started = lane.now()
    home = lane.shared or lane.ctx
    tctx = TaskCtx.of(home, base)
    shared, why = _share_base(lane, task, base)
    tree = lane.ctx.worktree_root / lane.ctx.run_id / lane.claim.phase / f"{BUILDER_TREE}{ident or task}"
    opened, said = lane_rollup.open_phase_worktree(home.repo, tree, base) if shared else (False, "")
    if not opened:
        why = why or f"no tree at the task's base {base[:12]} for its builder to read: {' '.join(said.split())[:300]}"
        lane.put([lane.row(task, "build", False, "failed", {"error": why[:500]}, started, ident=ident)])
        return None, why, started, tctx
    runner = builder_runner(lane.ctx.runner, tree)
    try:
        link_venv(home.repo, tree)
        return _run_build(lane, task, ident, started, tctx, runner, tree)
    finally:
        close_builder_threads(runner, task)  # while the tree they were cut from still exists
        remove_worktree(home.repo, tree)


BUILDER_TREE = "@tree-"  # the builder's tree's prefix: `@` keeps it apart from every task id (`epic_branches.scratch_dir`)


def builder_runner(runner: object, tree: Path) -> PhaseRunner:
    """Edge. The run's runner as one task's builder sees it: reading `tree`, a worktree at the task's base, the tip its
    change is applied to. A patch-returning node cuts its scratch at its runner's `repo_dir` HEAD, so a runner left at
    the shared checkout builds on whatever that checkout has checked out, not on the phase tip, and a revision cannot
    see the phase's own files (E1, 2026-11-21: `patch_outside_scratch`, then `patch_empty`). A view, never an
    assignment, since the lane's tasks build in parallel on one runner; its check commands are the runner's own."""
    return PhaseRunner(runner, tree, build_digest(tree) or None, list(getattr(runner, "check_commands", None) or []),
                       dict(getattr(runner, "gate_check_commands", None) or {}))


def builder_threads(task: str) -> tuple[str, ...]:
    """Pure. The named threads one build of `task` may open on its runner (`lifecycle_propose`): the build's own,
    keyed by the ticket, and the alternative plan's and its arbiter's under it."""
    return (task, f"{task}/plan_alternative", f"{task}/plan_arbitrate")


def close_builder_threads(runner: object, task: str) -> None:
    """Edge. Close the build's threads on `runner` (`builder_threads`), each with its scratch. A thread outlives its
    call until it is closed, and is keyed by the ticket alone, so a rebuild (`<task>-rebuild`, the same ticket) would
    otherwise resume the first build's session in its scratch, at the old base with the old edits; and every scratch
    would stay in TMPDIR for the life of the process. A runner with no threads (the API runners, the scripted one) has
    nothing to close; closing a thread never opened is nothing."""
    close = getattr(runner, "close_thread", None)
    if callable(close):
        for name in builder_threads(task):
            close(name)


def _run_build(lane: Lane, task: str, ident: str, started: str, tctx: TaskCtx,
               runner: object, tree: Path) -> tuple[Mapping[str, object] | None, str, str, TaskCtx]:
    """Edge. The task's build-only lifecycle run on `runner`, with its plan and build rows written (`_build`). `tree` is
    the builder's tree at the task's base: a rectify task's prompts name the marker lines it holds."""
    item = lane.items[task]
    with lane.store_lock:  # the task's refused attempts of this episode, whichever run made them
        refused = store_phases.task_attempt_rows(lane.conn, lane.claim.initiative, lane.claim.phase, task)
    feedback = lane_feedback.refusal_feedback(refused)
    if feedback:
        lane.log(f"lane: {task} is built again with why its last attempt was refused")
    markers = rectify_note(task, tree)
    body = lane_feedback.with_feedback(lane_feedback.with_feedback(plan_context(item, lane.handoffs), markers), feedback)
    invocation = lifecycle_invocation(tctx, item, body=body, fix_attempts=0)
    args = {**invocation.args, "run_id": f"{lane.ctx.run_id}:{ident or task}", "build_only": True}
    try:
        result = json.loads(json.dumps(lane.ctx.specs[LIFECYCLE].run(args, runner), default=str))
    except LimitStop as exc:
        lane.halted.set()
        lane.put([lane.row(task, "build", False, "stopped", {"error": str(exc)[:500]}, started, ident=ident)])
        return None, f"the account's limit stopped the build: {exc}", started, tctx
    except (ContractViolation, RunnerError) as exc:
        lane.put([lane.row(task, "build", False, "failed", {"error": str(exc)[:500]}, started, ident=ident)])
        return None, f"the build failed: {exc}", started, tctx
    rows = _rows_of(lane, result, task, started, ident)
    stopped = result.get("build_stopped")
    empty = None if stopped else empty_build_failure(task, as_mapping(result.get("build")))
    lane.put(with_build_error(rows, empty) if empty else rows, result)
    if empty:
        return None, empty, started, tctx
    return (None if stopped else result), str(stopped or ""), started, tctx


def _share_base(lane: Lane, task: str, base: str) -> tuple[bool, str]:
    """Edge. Make the task's base, a commit of the lane's clone, a commit of the shared checkout the task builds in:
    a local fetch under a ref private to the run, which `drop_refs` removes at the end. Nothing to do without a clone."""
    if lane.shared is None:
        return True, ""
    ref = lane_rollup.private_ref(lane.ctx.run_id, f"base/{task}")
    ok, said = git_in("-C", str(lane.ctx.repo), "update-ref", ref, base)
    if ok:
        ok, said = git_in("-C", str(lane.shared.repo), "fetch", "--no-tags", "--quiet", "--no-write-fetch-head",
                          str(lane.ctx.repo), f"+{ref}:{ref}")
    return ok, "" if ok else f"the task's base {base[:12]} could not be brought into the shared checkout: {said[:300]}"


def _cleanup(lane: Lane, tctx: TaskCtx, task: str) -> None:
    """Edge. The task's database and scratch, then its worktree (a pooled one goes back with the pool) and branch."""
    phase = lane.claim.phase
    drop_lane(tctx, phase, task)
    if tctx.pool is None:
        remove_worktree(tctx.repo, tctx.task_worktree(phase, task))
        git_in("-C", str(tctx.repo), "branch", "-D", tctx.scratch_branch(task))


def _origin_progress(lane: Lane, tip: str) -> dict[str, str]:
    """Edge. The tasks origin's phase branch at `tip` holds, each with its commit; and a `rollup` row written, as
    recovered, for each of them another lane landed without one (`missing_rollups`)."""
    c = lane.claim
    ok, text = lane_rollup.log_since(lane.ctx.repo, lane.base_sha, tip)
    if not ok:
        return {}
    done = lane_progress.read(text, c.initiative, c.phase).done
    with lane.store_lock:
        stored = store_phases.rollup_rows(lane.conn, [c.initiative])
    recovered = missing_rollups(done, stored, c.phase)
    if recovered:
        start = lane.now()
        lane.put([lane.row(t, "rollup", True, "recovered", {"recovered": True}, start, sha)
                  for t, sha in recovered.items()])
    return done


def _message(lane: Lane, task: str, merged_with: str = "") -> str:
    """The task's roll-up commit message: a revision task's (`review_loop.revision_task`) carries `Cox-Kind: revision`
    and its round, so git shows the round's revision is in. The merged path (`_collide`) passes `merged_with` to this
    same message, so a revision that collided still carries its kind and round."""
    c, item = lane.claim, lane.items[task]
    revision = item.get("kind") == "revision"
    return lane_rollup.message(c.initiative, c.phase, task, lane.ctx.run_id, str(item.get("title") or task),
                               kind="revision" if revision else "task",
                               round_=int(item.get("round") or 0) if revision else 0, merged_with=merged_with)


def _tip_tasks(lane: Lane, tip: str) -> dict[str, str]:
    """Edge. The phase's tasks the commits from the phase's base to `tip` carry in their trailers, each with its
    commit (`lane_progress.read`); empty when the log cannot be read."""
    ok, text = lane_rollup.log_since(lane.ctx.repo, lane.base_sha, tip)
    return dict(lane_progress.read(text, lane.claim.initiative, lane.claim.phase).done) if ok else {}


def _collide(lane: Lane, task: str, base: str, tip: str, diff: str) -> lane_merge.Merge | None:
    """Edge. The task's change does not apply onto the phase tip: merge it with what landed there (`lane_merge.resolve`)
    in a scratch worktree of the checkout the tasks build in, holding both sides, with the `merge_tasks` seat, then
    every colliding task's and this task's cheap checks and `verify` commands on the result. The claim is checked again after the merge, which may take minutes, and
    the `collision` row written: None when the claim was lost meanwhile, else what the merge came to. Called under the
    phase's local lock."""
    c, home = lane.claim, lane.shared or lane.ctx
    started = lane.now()
    scratch = lane.ctx.worktree_root / lane.ctx.run_id / c.phase / f"@merge-{task}"
    titles = {t: str(item.get("title") or t) for t, item in lane.items.items()}

    def ask(prompt: str) -> Mapping[str, object]:
        if lane.stopping():
            return {"resolved": False, "summary": "the lane is stopping"}
        if lane_merge.ROLE not in lane.ctx.bound:
            return {"resolved": False, "summary": f"no {lane_merge.ROLE} seat is bound"}
        try:
            return lane.ctx.runner.run(role=lane_merge.ROLE, tier="standard", schema=lane_merge.SCHEMA, task=task,
                                       prompt=prompt, context=as_list(lane.ctx.cartridge.get("context")))
        except LimitStop as exc:
            lane.halted.set()
            return {"resolved": False, "summary": f"the account's limit stopped the merge: {exc}"}
        except (ContractViolation, RunnerError) as exc:
            return {"resolved": False, "summary": f"the merge agent failed: {exc}"}

    def check(worktree: Path, since: str, side: str) -> tuple[lane_merge.Results, lane_merge.Results]:
        if lane.stopping():  # no check starts once the lane is stopping; none ran, so the merge is not taken
            return (), ()
        return task_checks(TaskCtx.of(home, since), worktree, phase=c.phase, label=f"@merge-{side}",
                           verify=verify_of(lane.items, side))

    shared, why = _share_base(lane, f"@merge-{task}", tip)
    opened, detail = lane_rollup.open_phase_worktree(home.repo, scratch, tip) if shared else (False, why)
    try:
        if opened:
            link_venv(home.repo, scratch)
            merged = lane_merge.resolve(scratch, base, tip, diff, task=task, title=titles[task], titles=titles,
                                        ask=ask, check=check)
        else:
            merged = lane_merge.Merge("rebuild", "", "", (), why=f"no scratch worktree for the merge: {detail[:300]}")
    finally:
        if scratch.exists():
            remove_worktree(home.repo, scratch)
    if not lane.fence.check():
        return None
    lane.log(f"lane: {task} collided with {merged.other or 'the phase tip'} on {', '.join(merged.files) or 'no file'}"
             f"; next: {merged.outcome}{' (' + merged.why[:300] + ')' if merged.why else ''}")
    failing: JsonObject = {t: [str(r.get("name")) for r in results if r.get("passed") is not True] or
                           ([] if results else ["(no check ran)"]) for t, results in merged.checks.items()}
    result: JsonObject = {**lane_merge.collision_row(task, merged.other, merged.files), "other_commit": merged.other_sha,
                          "others": [*merged.others], "tip": tip, "why": merged.why[:500], "failed_checks": failing}
    if not lane.put([lane.row(task, "collision", merged.outcome == "commit", merged.outcome, result, started, tip)]):
        return None
    return merged


Rolled = tuple[bool | None, str]  # (rolled up, the commit or why not); None asks for a rebuild on the tip it names


def _roll_up(lane: Lane, task: str, base: str, tctx: TaskCtx, started: str, merge: bool = True) -> Rolled:
    """Edge. The roll-up under the phase's local lock: apply, commit, check the claim, push, check it again, then the
    `rollup` row. A task the tip already carries (a stale lane landed it) is adopted, not applied twice. A change that
    does not apply goes to the merge agent once (`_collide`, unless `merge` is off): merged, it is committed with
    `Cox-Merged-With` and pushed like any roll-up; not, the task asks for a rebuild. A push that does not land goes to
    `lane_rollup.next_move`; only a lost claim stops the lane."""
    c = lane.claim
    ok, diff = lane_rollup.change(tctx.task_worktree(c.phase, task), base)
    if not ok:
        return False, f"the task's change could not be read: {diff[:300]}"
    text = _message(lane, task)
    with lane_rollup.phase_lock((lane.shared or lane.ctx).repo, c.initiative, c.phase):
        attempt = 0
        while True:
            attempt += 1
            if lane.stopping():
                return False, "the lane is stopping"
            tip = lane_rollup.head(lane.phase_worktree)
            if task in (on_tip := _tip_tasks(lane, tip)):
                _origin_progress(lane, tip)  # its `rollup` row, as recovered, when the lane that landed it wrote none
                lane.log(f"lane: {task} is already on {lane.branch} as {on_tip[task][:12]}; adopted, not applied again")
                return True, on_tip[task]
            sha, why = lane_rollup.apply_and_commit(lane.phase_worktree, diff, text)
            if sha is None and merge and lane_rollup.did_not_apply(why):
                merge = False  # one merge per roll-up: a merged change that will not apply either is a conflict
                merged = _collide(lane, task, base, tip, diff)
                if merged is None:
                    return False, "the claim was lost during the merge"
                if merged.outcome == "rebuild":
                    return None, tip
                diff = merged.change
                text = _message(lane, task, merged_with=merged.other)
                sha, why = lane_rollup.apply_and_commit(lane.phase_worktree, diff, text)
            if sha is None:
                lane.put([lane.row(task, "rollup", False, "conflict", {"reason": why[:500], "tip": tip}, started)])
                return False, why
            if not lane.fence.check():
                lane_rollup.reset_to(lane.phase_worktree, tip)
                return False, "the claim was lost before the push"
            outcome, said = lane_rollup.push(lane.phase_worktree, lane.branch)
            if outcome == "pushed":
                if not lane.fence.check():
                    return False, f"{sha[:12]} was pushed, but the claim was lost meanwhile: the next claim records it"
                lane.log(f"lane: {task} rolled up as {sha[:12]} on {lane.branch}")
                lane.put([lane.row(task, "rollup", True, "pushed", {"base": base, "parent": tip}, started, sha)])
                return True, sha
            held = lane.fence.check()
            origin, fetch_why = lane_rollup.fetch(lane.ctx.repo, lane.ctx.run_id, lane.branch) if held else (None, "")
            on_origin = _origin_progress(lane, origin) if origin else {}
            move = lane_rollup.next_move(held, origin, sha, tip, task in on_origin, attempt)
            lane.log(f"lane: {task}'s push of {sha[:12]} came back {outcome} ({' '.join(said.split())[:200]}"
                     f"{'; ' + fetch_why[:200] if fetch_why else ''}); next: {move}")
            if move == "done":
                lane.put([lane.row(task, "rollup", True, "pushed", {"base": base, "parent": tip}, started, sha)])
                return True, sha
            if move == "adopt":
                lane_rollup.reset_to(lane.phase_worktree, str(origin))
                return True, on_origin[task]
            if move == "reapply":
                lane_rollup.reset_to(lane.phase_worktree, str(origin))
                continue
            lane_rollup.reset_to(lane.phase_worktree, tip)
            if move == "retry":
                continue
            if move == "lost":
                return False, "the claim was lost after a push that did not land"
            return False, f"the push did not land in {attempt} tries: {' '.join(said.split())[:300]}"


def _task(lane: Lane, task: str, base: str) -> tuple[bool, str]:
    """Edge. One task, start to roll-up, on a thread of the lane's pool: (rolled up, the commit or why not). A task
    whose collision the merge agent could not land is built once more, on the phase tip it collided on, and that
    roll-up gets no second merge."""
    rolled, detail = _attempt(lane, task, base)
    if rolled is None:
        with lane_rollup.phase_lock((lane.shared or lane.ctx).repo, lane.claim.initiative, lane.claim.phase):
            tip = lane_rollup.head(lane.phase_worktree) or detail  # the tip now: another task may have landed since
        lane.log(f"lane: rebuilding {task} on {tip[:12]}")
        rolled, detail = _attempt(lane, task, tip, rebuild=True)
    return bool(rolled), detail


def _attempt(lane: Lane, task: str, base: str, rebuild: bool = False) -> Rolled:
    """Edge. Build the task on `base`, check it, roll it up; a rebuild's build and checks rows keyed `<task>-rebuild`."""
    if lane.stopping():
        return False, "the lane is stopping"
    ident = f"{task}-rebuild" if rebuild else ""
    result, why, started, tctx = _build(lane, task, base, ident)
    try:
        if result is None:
            return False, why
        if lane.stopping():  # no check starts once the lane is stopping: nobody would be left to stop it
            return False, "the lane is stopping"
        phase = lane.claim.phase
        record = build_task(tctx, phase=phase, task=task, result=result, verify=verify_of(lane.items, task))
        for row in record["evidence"]:  # the record's timeouts row is read in the run log, as the lane keeps no evidence
            if row.get("check") == "checks:timeouts":
                lane.log(f"lane: {task}: {row['check']}: {row.get('output', '')}")
        checked = json.loads(json.dumps(with_checks(result, record.get("checks") or [], lane.ctx.run_id), default=str))
        if not lane.put(_rows_of(lane, checked, task, started, ident), checked):
            return False, "the claim was lost"
        if quarantined := record.get("quarantine"):
            return False, str(quarantined)
        rolled, detail = _roll_up(lane, task, base, tctx, started, merge=not rebuild)
        if rolled and isinstance(result.get("handoff"), Mapping):
            lane.handoffs[task] = cast(Mapping[str, Any], result["handoff"])
        return rolled, detail
    finally:
        _cleanup(lane, tctx, task)


SMOKE_HISTORY = 200  # the latest passed smoke rows of every phase: where a host's usual smoke time is read from
SMOKE_SCRATCH = "@smoke"  # the smoke's scratch name: `@` keeps it apart from every task id (`epic_branches.scratch_dir`)


def _smoke(lane: Lane, tip: str, round_: int) -> bool:
    """Edge. The phase smoke at `tip` before review round `round_`, in the phase worktree (checked out at `tip`): the
    level gate run once, or an earlier passing run of it on this host (the worker) at this tip reused
    (`lane_smoke.reusable`), then the `smoke` step row. True when the lane carries on to the review: the smoke passed,
    or it failed for a reason that is not a harness fault (`reviewable`) and the review takes it as evidence. False
    for a harness fault, a stopping lane, and a lost claim, which writes no row.

    The phase worktree is in the lane's own clone when it has one (`_own_clone`), which has no venv; the tasks build
    in the shared checkout and their checks run under its venv. The smoke runs under that same venv: its `bin` is
    already first on the lane's PATH (`cox route launch`), and the worktree's `.venv` is linked to it as a task
    worktree's is (`link_venv`), for `uv run` and `.venv/bin/...` lines. The gate lock is the shared checkout's, the
    one every lane and the lander of this repository take on this machine.

    A smoke file the goal or an earlier round's reason or revision names, and the phase worktree holds, runs as one more
    check (`named_smoke_checks`), so a revise phase with no level gate still has a row for it. A named file missing at
    the tip (a typo, a file the revision deleted) adds nothing. Only the level checks gate the lane
    (`gated`): a failed named check is a failed check in the row, which the next review reads.

    The lane runs it once every task has rolled up; L6 runs it again after each revision, with that round's number."""
    c, ctx = lane.claim, lane.ctx
    shared = lane.shared or ctx
    started = lane.now()
    with lane.store_lock:
        rounds = review_loop.rounds_of(store_phases.review_rounds(lane.conn, c.initiative, c.phase))
    named = [text for r in review_loop.episode(rounds) for text in (r.reason, str(r.revision.get("body") or ""))]
    kept = [f for f in smoke_proof.smoke_files(lane.goal, *named) if (lane.phase_worktree / f).is_file()]
    checks = lane_smoke.named_smoke_checks(ctx.level_checks, kept)  # the files the goal or a review names, at the tip
    cmds = [str(check.get("cmd") or "") for check in checks]
    with lane.store_lock:
        prior = lane_smoke.reusable(store_phases.smoke_rows(lane.conn, c.initiative, c.phase), tip, cmds, c.worker)
        history = store_phases.recent_smoke_rows(lane.conn, SMOKE_HISTORY, c.worker) if prior is None else []
    results: list[dict[str, object]] = []
    run_timing: dict[str, object] | None = None
    if prior is not None:
        smoke = lane_smoke.Smoke(True, "reused")
        stored = prior.get("result_json")
        earlier = cast("Sequence[Mapping[str, object]]", stored.get("checks") or []) if isinstance(stored, Mapping) else []
        result = lane_smoke.result_json(tip, cmds, c.worker, smoke, earlier,
                                        reused_from=str(prior.get("run_id") or ""))
    else:
        if lane.stopping():  # no check starts once the lane is stopping, and a lost claim writes no row
            return False
        if checks:
            lane.log(f"lane: the phase smoke runs at {tip[:12]}: {'; '.join(cmds)}")
            factor, problem = lane_smoke.scale_of(os.environ.get(lane_smoke.SCALE_VAR))
            if factor != 1.0 or problem:
                lane.log(f"lane: the phase smoke's timeouts are scaled by {factor:g}" + (f": {problem}" if problem else ""))
            env = checks_env(ctx, {LANE_BASE_VAR: lane.base_sha}, c.phase, SMOKE_SCRATCH, gate=True)
            link_venv(shared.repo, lane.phase_worktree)
            try:
                with repo_gate_lock(shared.repo):
                    began = time.monotonic()
                    results = list(run_checks(lane.phase_worktree, lane_smoke.scale_timeouts(checks, factor), env=env,
                                              log_dir=ctx.runs_dir / ctx.run_id / "checks" / c.phase / SMOKE_SCRATCH / f"round-{round_}",
                                              log_prefix=f"checks/{c.phase}/{SMOKE_SCRATCH}/round-{round_}/"))
                    took = round(time.monotonic() - began, 1)
                run_timing = lane_smoke.timing(took, lane_smoke.usual_s(history, cmds))
            finally:
                drop_lane(ctx, c.phase, SMOKE_SCRATCH)
        smoke = lane_smoke.gated(results)
        result = lane_smoke.result_json(tip, cmds, c.worker, smoke, results, run_timing=run_timing)
        if run_timing and run_timing["slow"]:  # information only: nothing below reads it
            lane.log(f"lane: the phase smoke took {run_timing['duration_s']:.0f}s against a usual "
                     f"{run_timing['usual_s']:.0f}s on {c.worker}: look at the host's load or docker, not the phase")
    row = step_row(run_id=ctx.run_id, step=step_key("phase", "", "smoke", round_), initiative=c.initiative,
                   phase=c.phase, task_id="", kind="smoke", round_=round_, ok=smoke.ok, verdict=smoke.verdict,
                   result=cast(JsonObject, json.loads(json.dumps(result, default=str))), finished_at="",
                   started_at=started, subject_sha=tip, worker=c.worker, claim_epoch=c.epoch)
    written = lane.put([row], {"checks": results})
    lane.log(f"lane: the phase smoke at {tip[:12]} {smoke.verdict}"
             + (f", flaky: {', '.join(smoke.flaky)}" if smoke.flaky else "")
             + (f": {' '.join(smoke.reason.split())[:300]}" if smoke.reason else "")
             + ("; the smoke files a review named failed, for the review to read"
                if lane_smoke.named_failed(results) else "")
             + ("" if written else "; its row was not written, the claim is gone"))
    return (smoke.ok or smoke.reviewable) and written


# -- the review loop (L6) --------------------------------------------------------------------------------------------

def _revisions_at(lane: Lane, tip: str) -> tuple[int, ...]:
    """Edge. The review rounds whose revision commit the phase branch holds at `tip` (`lane_progress.read`)."""
    ok, text = lane_rollup.log_since(lane.ctx.repo, lane.base_sha, tip)
    return lane_progress.read(text, lane.claim.initiative, lane.claim.phase).revisions if ok else ()


def _smoke_at(lane: Lane, tip: str, number: int) -> Mapping[str, object]:
    """Edge. This run's smoke before round `number` at `tip`, as the review reads it: its verdict, each check with
    the command it ran, and whether its level gate failed for real (`reviewable`); empty when there is none."""
    c = lane.claim
    with lane.store_lock:
        rows = store_phases.smoke_rows(lane.conn, c.initiative, c.phase, lane.ctx.run_id)
    row = next((r for r in reversed(rows) if r.get("round") == number and r.get("subject_sha") == tip), None)
    result = row.get("result_json") if row is not None else None
    if row is None or not isinstance(result, Mapping):
        return {}
    found = cast("Mapping[str, object]", result)
    cmds = [str(x) for x in cast("list[object]", found.get("cmds") or [])]
    checks = [cast("Mapping[str, object]", x) for x in cast("list[object]", found.get("checks") or []) if isinstance(x, Mapping)]
    named = [{**ch, **({"cmd": cmds[i]} if len(cmds) == len(checks) else {})} for i, ch in enumerate(checks)]
    return {"verdict": str(row.get("verdict") or ""), "reason": str(found.get("reason") or ""), "checks": named,
            "reviewable": found.get("reviewable") is True}


def _cost(lane: Lane, tasks: Sequence[str]) -> float:
    """Edge. What this run's model calls for `tasks` (a round's review, a revision's build) cost, by `node_calls`."""
    if not tasks:
        return 0.0
    p = lane.conn.dialect.placeholder
    with lane.store_lock:
        found = lane.conn.query_one(
            f"SELECT COALESCE(SUM(cost_usd), 0) FROM node_calls WHERE run_id = {p} "
            f"AND task_id IN ({', '.join(p for _ in tasks)})", (lane.ctx.run_id, *tasks))
    value = found[0] if found is not None else 0
    return float(value) if isinstance(value, int | float) else 0.0


def review_diff(worktree: Path, base_sha: str, tip: str) -> tuple[bool, str]:
    """Edge. The phase's own change, for its reviewer: `git diff base_sha...tip`, from the merge base of the base and
    the tip, so a base that has moved on since the phase was cut (other phases landed on `init/`) shows none of their
    work, as deletions or otherwise."""
    return git_raw("-C", str(worktree), "diff", "--no-color", "--no-renames", f"{base_sha}...{tip}")


def _run_smoke_files(lane: Lane, tip: str, todo: Sequence[str]) -> list[initiative_smoke.SmokeRow]:
    """Edge. Each smoke file in `todo` run once in the review worktree at `tip`, as one row each; a file whose check
    returned no result has none."""
    c, ctx = lane.claim, lane.ctx
    lane.log(f"lane: the initiative's smoke files run at {tip[:12]}: {' '.join(todo)}")
    checks = [{"name": f"smoke-file:{f}", "cmd": smoke_proof.smoke_command([f]), "timeout": lane_smoke.NAMED_SMOKE_TIMEOUT_S}
              for f in todo]
    factor, _ = lane_smoke.scale_of(os.environ.get(lane_smoke.SCALE_VAR))
    shared = lane.shared or ctx
    env = checks_env(ctx, {LANE_BASE_VAR: lane.base_sha}, c.phase, SMOKE_SCRATCH, gate=True)
    link_venv(shared.repo, lane.phase_worktree)
    try:
        with repo_gate_lock(shared.repo):
            results = list(run_checks(lane.phase_worktree, lane_smoke.scale_timeouts(checks, factor), env=env,
                                      log_dir=ctx.runs_dir / ctx.run_id / "checks" / c.phase / SMOKE_SCRATCH,
                                      log_prefix=f"checks/{c.phase}/{SMOKE_SCRATCH}/"))
    finally:
        drop_lane(ctx, c.phase, SMOKE_SCRATCH)
    by_name = {str(r.get("name")): r for r in results}
    return [initiative_smoke.row_from_check(f, by_name[f"smoke-file:{f}"], "lane-run")
            for f in todo if f"smoke-file:{f}" in by_name]


def _initiative_smoke_rows(lane: Lane, tip: str) -> list[dict[str, object]]:
    """Edge. One row per smoke file the initiative adds or changes between `lane.base_sha` and `tip`, for the initiative
    review's input (`smoke_rows`): the suite's own row where a suite ran at exactly `tip` and selected the file, else
    the file run once here, at `tip`, in the review worktree. A file the worktree lacks, or that a stopping lane never
    started, is a `skipped` row. No phase's smoke row is read, so a revision phase's earlier run is never reused."""
    c = lane.claim
    ok, text = git_raw("-C", str(lane.phase_worktree), "diff", "--name-only", "--no-renames", "--diff-filter=d",
                       f"{lane.base_sha}...{tip}", "--", "smoke")
    changed = sorted(smoke_proof.smoke_files(*text.splitlines())) if ok else []
    with lane.store_lock:
        stored_rows = store_phases.suite_rows(lane.conn, c.initiative, lane.scope)
    suite = initiative_smoke.suite_smoke_rows(*initiative_smoke.suite_at_tip(stored_rows, tip))
    todo = [f for f in initiative_smoke.unrun_files(changed, suite) if (lane.phase_worktree / f).is_file()]
    ran = _run_smoke_files(lane, tip, todo) if todo and not lane.stopping() else []
    merged = initiative_smoke.merge_rows(changed, suite, ran)
    lane.log(f"lane: the initiative review's smoke rows at {tip[:12]}: "
             + ("; ".join(f"{r.path} {r.status} ({r.source})" for r in merged) or "none"))
    return initiative_smoke.as_input(merged)


def _review(lane: Lane, rounds: Sequence[review_loop.Round], number: int, tip: str, progress: review_loop.Progress,
            pending_usd: float) -> bool:
    """Edge. Review round `number` of the phase at `tip`: the `phase-review` graph over the branch's diff against its
    base, with the smoke as evidence; then its step rows and the round, in one fenced write. A revise carries its one
    revision task (`review_loop.revision_task`), and one the budget cannot buy is written as the quarantine it comes
    to (`review_loop.recorded`). Whether a round was written: a review that decided nothing writes its failed
    `review` row and no round."""
    c, ctx = lane.claim, lane.ctx
    started = lane.now()
    ok, diff = review_diff(lane.phase_worktree, lane.base_sha, tip)
    held = review_loop.episode(rounds)
    titles = [f"{t}: {item.get('title') or t}" for t, item in lane.items.items() if item.get("kind") != "revision"]
    with lane.store_lock:
        rulings = rulings_for(lane.conn, c, lane.initiative_items or lane.items)
        fat = (initiative_review.fat_left(store_phases.phase_rounds(lane.conn, c.initiative))
               if c.phase == initiative_review.QUEUE_PHASE else [])
        filed = store_phases.intake_titles(
            lane.conn, [initiative_review.cleanup_title(line.partition(": ")[0], c.initiative) for line in fat])
    carried = initiative_review.carried_lines(fat, filed, c.initiative)
    smoke_rows = _initiative_smoke_rows(lane, tip) if c.phase == initiative_review.QUEUE_PHASE else []
    smoke_row = _smoke_at(lane, tip, number)
    args = review_args(ctx.run_id, ctx.date, ctx.cartridge, c, number, lane.goal, titles, diff if ok and diff.strip() else "",
                       smoke_row, held, rulings, fat, smoke_rows)
    try:
        # The reviewers read the phase at the tip they judge, never the shared checkout's HEAD (`builder_runner`).
        reviewer = builder_runner(ctx.runner, lane.phase_worktree)
        result = json.loads(json.dumps(ctx.specs[PHASE_REVIEW].run(args, reviewer), default=str))
    except LimitStop as exc:
        lane.halted.set()
        result = {"harness_fault": f"the account's limit stopped the review: {exc}"}
    except (ContractViolation, RunnerError) as exc:
        result = {"harness_fault": f"the review failed: {exc}"}
    if not ok:
        result = {"harness_fault": f"the phase branch's diff could not be read: {diff[:300]}"}
    rows = phase_review_rows(result, run_id=ctx.run_id, initiative=c.initiative, phase=lane.scope, round_=number,
                             subject_sha=tip, started_at=started, claim_epoch=c.epoch, worker=c.worker)
    if result.get("harness_fault"):
        lane.put(rows, result)
        lane.log(f"lane: review round {number} decided nothing: {' '.join(str(result['harness_fault']).split())[:300]}")
        return False
    cost = pending_usd + _cost(lane, [f"{c.phase}-review-{number}"])
    spent = sum(r.cost_usd for r in held) + cost
    verdict, reason, left = review_loop.recorded(rounds, number, str(result.get("verdict") or ""),
                                                 str(result.get("reason") or ""), progress, spent=spent,
                                                 budget=lane.budget, output=result,
                                                 smoke_failed=smoke_row.get("reviewable") is True)
    revision = ({} if verdict != "revise" else review_loop.revision_task(number, result) if lane.rows_phase is None
                else initiative_review.revision_task(c.initiative, number, result))
    decided = round_row(initiative=c.initiative, phase=lane.scope, round_=number, verdict=verdict, reason=reason,
                        head_sha=tip, revision=cast(JsonObject, revision), evidence_step=step_key("phase", "", "review", number),
                        run_id=ctx.run_id, worker=c.worker, claim_epoch=c.epoch, cost_usd=round(cost, 6))
    written = lane.put(rows, result, rounds=[decided])
    lane.log(f"lane: review round {number} at {tip[:12]}: {verdict}" + (f": {' '.join(reason.split())[:300]}" if reason else "")
             + ("" if written else "; not written, the claim is gone"))
    # A cap approval over fat: the fat is filed as an intake, the `left` that built the approval's reason. The
    # initiative review files its own too, minus the fat whose phase has a filed intake (`carried`). A recorded
    # reason alone is not carried: a phase whose filing failed, or whose lane died after the round, is filed here.
    # The round is written before the intake, and a filing that fails never touches the approval.
    if written and left is not None and (path := file_phase_fat_follow_up(ctx, c.phase, not_carried(left, carried))):
        lane.log(f"lane: filed the fat the review left at the cap: {path}")
    return written


def _revise(lane: Lane, revision: Mapping[str, object]) -> tuple[bool, str]:
    """Edge. Build the round's one revision task on the phase tip and roll it up as the round's revision commit, as
    any task of the phase is (`_task`): (rolled up, the commit or why not)."""
    task = str(revision.get("id") or "")
    if not task:
        return False, "the round names no revision task"
    lane.items = {**lane.items, task: cast("Mapping[str, Any]", revision)}
    base = lane_rollup.head(lane.phase_worktree)
    lane.log(f"lane: building {task} on {base[:12]}")
    try:
        return _task(lane, task, base)
    except Exception as exc:  # a bug in the build fails the revision, never the lane's record
        return False, f"{type(exc).__name__}: {exc}"


def _review_phase(lane: Lane) -> bool:
    """Edge. The review loop, once every task has rolled up: each step `review_loop.next` gives, until it finishes the
    phase (True: a round approved or quarantined it, and the worker finishes the claim on that round) or a step fails
    (False: a smoke could not be judged (a harness fault), a review decided nothing, a revision did not roll up, or
    the lane is stopping). A smoke that failed for real is a smoke that has run: the review takes it as evidence. Each
    step re-reads the rounds from the store and the revisions from git, so a lane that claims midway carries on where
    the last one stopped; only the smoke is the run's own, since a new tip needs its own."""
    c = lane.claim
    smoked: set[tuple[int, str]] = set()  # (round, tip) whose smoke ran in this run, passed or failed for real
    pending = 0.0  # the revision built since the last round, until a round counts it
    taken: set[tuple[str, int, str]] = set()  # every step this run took, at the tip it took it
    while not lane.stopping():
        tip = lane_rollup.head(lane.phase_worktree)
        with lane.store_lock:
            rounds = review_loop.rounds_of(store_phases.review_rounds(lane.conn, c.initiative, c.phase))
        progress = review_loop.Progress.of(_revisions_at(lane, tip), {n for n, at in smoked if at == tip})
        spent = sum(r.cost_usd for r in review_loop.episode(rounds)) + pending
        step = review_loop.next(rounds, progress, spent=spent, budget=lane.budget)
        if (step.action, step.round, tip) in taken:  # a step that left nothing changed would only be taken again
            lane.log(f"lane: {step.action} of round {step.round} at {tip[:12]} changed nothing; stopping the review loop")
            return False
        taken.add((step.action, step.round, tip))
        if step.action == "finish":
            if (closing := review_loop.unwritten(rounds, step)) is not None:
                decided = round_row(initiative=c.initiative, phase=c.phase, round_=closing.number, verdict=closing.verdict,
                                    reason=closing.reason, head_sha=tip, run_id=lane.ctx.run_id, worker=c.worker,
                                    claim_epoch=c.epoch)
                if not lane.put([], rounds=[decided]):
                    return False
                step = review_loop.Step("finish", closing.number, step.outcome, step.reason)
            lane.log(f"lane: the phase review finished {c.phase} {step.outcome} in round {step.round}"
                     + (f": {' '.join(step.reason.split())[:300]}" if step.reason else ""))
            return True
        if step.action == "smoke":
            if not _smoke(lane, tip, step.round):
                return False
            smoked.add((step.round, tip))
        elif step.action == "review":
            if not _review(lane, rounds, step.round, tip, progress, pending):
                return False
            pending = 0.0
        else:
            held = next(r for r in rounds if r.number == step.round)
            rolled, detail = _revise(lane, held.revision)
            pending += _cost(lane, [str(held.revision.get("id") or "")])
            if not rolled:
                lane.log(f"lane: the revision of round {step.round} did not roll up: {' '.join(detail.split())[:300]}")
                return False
    return False


# -- the initiative review (D2) ------------------------------------------------------------------------------------

SUITE_SCRATCH = "@suite"  # the suite's scratch name, kept apart from every task id as the smoke's is


def _suite(lane: Lane, tip: str, round_: int) -> bool:
    """Edge. The full suite at `tip`, once initiative review round `round_` approved it: the `ticket` gate (the
    cartridge's `ticket_checks`, then the `# level: initiative` section of the tip's own `.agent-checks`), run once in
    the review worktree under the repository's gate lock, then one `suite` step row (`phase/suite/<round>`, the
    initiative's own, phase ''). A suite that already passed at `tip`, in any run, is not run again. Whether it
    passed; a lost claim writes no row and is False."""
    c, ctx = lane.claim, lane.ctx
    with lane.store_lock:
        stood = initiative_review.suite_at(store_phases.suite_rows(lane.conn, c.initiative, lane.scope), tip)
    if stood is not None and stood.ok:
        lane.log(f"lane: the suite already passed at {tip[:12]} (run {stood.run_id})")
        return True
    checks = tree_gate_checks(ctx.landing_areas, "ticket", lane.phase_worktree)
    cmds = [str(check.get("cmd") or "") for check in checks]
    shared = lane.shared or ctx
    started = lane.now()
    results: list[dict[str, object]] = []
    if checks:
        lane.log(f"lane: the suite runs at {tip[:12]}: {'; '.join(cmds)}")
        env = checks_env(ctx, {LANE_BASE_VAR: lane.base_sha}, c.phase, SUITE_SCRATCH, gate=True)
        link_venv(shared.repo, lane.phase_worktree)
        try:
            with repo_gate_lock(shared.repo):
                results = list(run_checks(lane.phase_worktree, checks, env=env,
                                          log_dir=ctx.runs_dir / ctx.run_id / "checks" / c.phase / SUITE_SCRATCH,
                                          log_prefix=f"checks/{c.phase}/{SUITE_SCRATCH}/"))
        finally:
            drop_lane(ctx, c.phase, SUITE_SCRATCH)
    suite = lane_smoke.outcome(results, prefix=initiative_review.SUITE_FAILED)
    result = lane_smoke.result_json(tip, cmds, c.worker, suite, results)
    row = step_row(run_id=ctx.run_id, step=step_key("phase", "", "suite", round_), initiative=c.initiative,
                   phase=lane.scope, task_id="", kind="suite", round_=round_, ok=suite.ok, verdict=suite.verdict,
                   result=cast(JsonObject, json.loads(json.dumps(result, default=str))), finished_at="",
                   started_at=started, subject_sha=tip, worker=c.worker, claim_epoch=c.epoch)
    written = lane.put([row], {"checks": results})
    lane.log(f"lane: the suite at {tip[:12]} {suite.verdict}"
             + (f": {' '.join(suite.reason.split())[:300]}" if suite.reason else "")
             + ("" if written else "; its row was not written, the claim is gone"))
    return suite.ok and written


def _merged_phases(lane: Lane) -> frozenset[str]:
    """Edge. The phases the initiative's landing record holds merged into its branch: the lander's word for what the
    branch carries, read again before each step, since a revision phase merges between two rounds."""
    from harness.landing_store import get_record

    with lane.store_lock:
        record = get_record(lane.conn, lane.claim.initiative) or {}
    return frozenset(p for p, entry in (record.get("phases") or {}).items() if entry.get("state") == "merged")


def _review_initiative(lane: Lane, tip: str) -> bool:
    """Edge. The initiative review loop at `tip`, each step `initiative_review.next_step` gives: a round (`_review`,
    the initiative's diff against its parent); then, on approve, the suite (`_suite`). True once the claim is the
    worker's to finish: an approval whose suite passed, a quarantine, or a revise, whose revision phase the chair
    writes; False when a review decided nothing, the suite failed, or the lane is stopping. Each step re-reads the
    rounds from the store, so a lane that claims midway carries on where the last one stopped."""
    c = lane.claim
    taken: set[tuple[str, int]] = set()
    while not lane.stopping():
        with lane.store_lock:
            rounds = review_loop.rounds_of(store_phases.review_rounds(lane.conn, c.initiative, lane.scope))
        spent = sum(r.cost_usd for r in review_loop.episode(rounds))
        step, progress = initiative_review.next_step(rounds, _merged_phases(lane), spent=spent, budget=lane.budget)
        if (step.action, step.round) in taken:  # a step that left nothing changed would only be taken again
            lane.log(f"lane: {step.action} of initiative round {step.round} changed nothing; stopping the review")
            return False
        taken.add((step.action, step.round))
        if step.action == "review":
            if not _review(lane, rounds, step.round, tip, progress, 0.0):
                return False
            continue
        if step.action == "build_revision":
            lane.log(f"lane: initiative review round {step.round} asked for {initiative_review.revision_phase(step.round)}; "
                     "the chair writes it, and the review waits until it has merged")
            return True
        if (closing := review_loop.unwritten(rounds, step)) is not None:
            decided = round_row(initiative=c.initiative, phase=lane.scope, round_=closing.number, verdict=closing.verdict,
                                reason=closing.reason, head_sha=tip, run_id=lane.ctx.run_id, worker=c.worker,
                                claim_epoch=c.epoch)
            if not lane.put([], rounds=[decided]):
                return False
        lane.log(f"lane: the initiative review finished {c.initiative} {step.outcome} in round {step.round}"
                 + (f": {' '.join(step.reason.split())[:300]}" if step.reason else ""))
        return _suite(lane, tip, step.round) if step.outcome == "approved" else True
    return False


def _run_initiative(ctx: Ctx, claim: LaneClaim, conn: Connection, fence: Fence, items: Sequence[Mapping[str, Any]],
                    log: Callable[[str], None], phase_worktree: Path, open_conn: Callable[[], Connection],
                    shared: Ctx | None, goal: str, row: Mapping[str, object]) -> int:
    """Edge. The lane of an `initiative_review` row (D2): the initiative branch, as origin holds it, reviewed against
    its parent in a worktree at its tip (`_review_initiative`), every round and step row the initiative's own. The
    lane reads the branch and never writes it: the lander is its only writer."""
    from harness.landing_store import get_record

    record = get_record(conn, claim.initiative) or {}
    branch, parent = str(record.get("branch") or ""), str(record.get("parent") or "")
    if not branch or not parent:
        log(f"lane: {claim.initiative} has no landing record naming its branch and parent: nothing to review")
        return EXIT_FAILED
    tip, why = lane_rollup.fetch(ctx.repo, ctx.run_id, branch)
    if why or tip is None:
        log(f"lane: {why}" if why else f"lane: origin has no {branch}: the initiative review reads origin's copy")
        return EXIT_FAILED
    found = _base(ctx.repo, ctx.run_id, [parent])
    if isinstance(found, str):
        log(f"lane: no parent to review {branch} against: {found}")
        return EXIT_FAILED
    budget = row.get("budget_usd")
    tasks = initiative_tasks(items)
    lane = Lane(ctx, claim, conn, fence, phase_worktree, branch, found[1], {str(t["id"]): t for t in tasks}, log,
                open_conn, shared=shared, goal=goal, budget=float(budget) if isinstance(budget, int | float) else 0.0,
                rows_phase=initiative_review.rounds_phase(claim.phase))
    finished = False
    try:
        ok, detail = lane_rollup.open_phase_worktree(ctx.repo, phase_worktree, tip)
        if not ok:
            log(f"lane: the review worktree could not be opened at {tip[:12]}: {detail[:300]}")
            return EXIT_FAILED
        log(f"lane: {claim.initiative}: the initiative review of {branch} at {tip[:12]} against {parent}")
        finished = _review_initiative(lane, tip)
    finally:
        lane.close()
    if fence.lost.is_set():
        log(f"lane: the claim was lost ({fence.why}); nothing more was written")
    return exit_code(fence.lost.is_set(), [], finished)


def _schedule(lane: Lane, dag: Mapping[str, Sequence[str]], done: Sequence[str], threads: int) -> dict[str, str]:
    """Edge. Start each task once its needs have rolled up, up to `threads` at once, until none is left to start;
    the tasks that failed, with why. A task blocked behind a failed one is never started."""
    rolled, failed = set(done), dict[str, str]()
    building: dict[Future[tuple[bool, str]], str] = {}
    pool = ThreadPoolExecutor(max_workers=max(threads, 1), thread_name_prefix="lane-task")
    try:
        while True:
            if not lane.stopping():
                for task in lane_plan.next_tasks(dag, rolled, building.values(), threads - len(building), failed):
                    base = lane_rollup.head(lane.phase_worktree)
                    lane.log(f"lane: building {task} on {base[:12]}")
                    building[pool.submit(_task, lane, task, base)] = task
            if not building:
                break
            finished, _ = wait(building, timeout=WATCH_S, return_when=FIRST_COMPLETED)
            for future in finished:
                task = building.pop(future)
                try:
                    ok, detail = future.result()
                except Exception as exc:  # a bug in one task's thread fails that task, never the lane's record
                    ok, detail = False, f"{type(exc).__name__}: {exc}"
                if ok:
                    rolled.add(task)
                else:
                    failed[task] = detail
                    lane.log(f"lane: {task} failed: {' '.join(detail.split())[:300]}")
    except SystemExit:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True, cancel_futures=True)
    for task in lane_plan.blocked(dag, failed):
        failed.setdefault(task, "a task it needs failed")
    return failed


def _base(lane_repo: Path, run_id: str, candidates: Sequence[str]) -> tuple[str, str] | str:
    """Edge. The first candidate base on origin as (branch, sha), or why none could be read."""
    for name in candidates:
        sha, why = lane_rollup.fetch(lane_repo, run_id, name)
        if why:
            return why
        if sha is not None:
            return name, sha
    return f"none of {', '.join(candidates)} is on origin"


def _own_clone(ctx: Ctx, log: Callable[[str], None]) -> Ctx:
    """Edge. The run's context on a clone of its own (`repo_cache.lane_clone_dir`), borrowed from this worker's git
    mirror so it fetches from origin only what the mirror lacks (`worktree.clone_worktree`). The clone's `origin` is
    the shared checkout's, so every fetch and push of the lane goes to origin; the mirror is never a remote, and the
    clone keeps none of its objects borrowed, and it runs the shared checkout's hooks. Only the roll-ups and pushes
    happen in it; the tasks still build in the shared checkout (`Lane.shared`), with its warm pool. The clone's
    context has no pool of its own: pooled worktrees belong to the shared checkout and outlive the run.
    The shared checkout, unchanged, when it names no origin or the clone fails: the lane still runs, slower."""
    ok, said = git_in("-C", str(ctx.repo), "remote", "get-url", "origin")
    if not ok or not said.strip():
        log(f"lane: no origin to clone from, so the lane builds in the shared checkout: {said[:200]}")
        return ctx
    url = repo_cache.absolute_url(said.strip(), ctx.repo)
    dest = repo_cache.lane_clone_dir(ctx.worktree_root, ctx.run_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cloned = clone_worktree(url, dest, cache_root=repo_cache.cache_root(os.environ, os.path.expanduser("~")))
    log(f"lane: {cloned.trace(url)}")
    if not cloned.ok:
        log(f"lane: its own clone failed, so the lane builds in the shared checkout: {cloned.detail[:300]}")
        shutil.rmtree(dest, ignore_errors=True)
        return ctx
    # The shared checkout's hooks still run on the lane's commits and pushes, as they did when the lane built there.
    found, hooks = git_in("-C", str(ctx.repo), "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    if found and hooks.strip():
        git_in("-C", str(dest), "config", "core.hooksPath", hooks.strip())
    return replace(ctx, repo=dest, pool=None)


def _hold_run_lock(ctx: Ctx) -> int:
    """Edge. Take this lane's lock (`repo_cache.lane_lock_file`) and return its descriptor, held until the lane closes
    it: the proof, to any other lane's sweep on this machine, that this run folder is live. The kernel drops it when
    the process dies, however it dies, so no pidfile or clock is consulted."""
    path = repo_cache.lane_lock_file(ctx.worktree_root, ctx.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _try_run_lock(worktree_root: Path, run_id: str) -> int | None:
    """Edge. The run's lane lock taken without waiting: its descriptor, -1 when the run folder has no lock file (a lane
    that died before taking it, or older code), None when a live lane holds it."""
    try:
        fd = os.open(repo_cache.lane_lock_file(worktree_root, run_id), os.O_RDWR)
    except FileNotFoundError:
        return -1
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _sweep_dead_clones(ctx: Ctx) -> list[str]:
    """Edge. Remove the run folder of every dead run that holds a lane clone, whatever its phase: a killed lane's
    clone is a whole checkout, so it does not wait for the next lane of its own phase (`lane_rollup.sweep`). A run is
    dead when its lane lock is free (`_try_run_lock`); each dead one's lock is held while its folder goes."""
    holders = sorted(p.parent.name for p in ctx.worktree_root.glob(f"*/{repo_cache.LANE_CLONE}"))
    taken = {run: _try_run_lock(ctx.worktree_root, run) for run in holders if run != ctx.run_id}
    try:
        dead = repo_cache.dead_clones({run: fd is None for run, fd in taken.items()})
        lane_rollup.sweep_runs(ctx.repo, ctx.worktree_root, dead)
        return dead
    finally:
        for fd in taken.values():
            if fd is not None and fd >= 0:
                os.close(fd)


class LostWatch:
    """Edge. A thread of its own that runs `overdue` once the fence lost its claim `grace_s` ago (`lost_overdue`),
    unless it was disarmed first. The lane disarms it as its own cleanup starts (`run_lane`'s `finally`): what is stuck
    is the work, never the cleanup, and a cleanup killed in the shared checkout would leave its git `*.lock` behind.
    Disarming and `overdue` take one lock, so once `disarm` returns `overdue` never starts."""

    def __init__(self, fence: Fence, overdue: Callable[[], None], grace_s: float = LOST_EXIT_S,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._fence, self._overdue, self._grace_s, self._monotonic = fence, overdue, grace_s, monotonic
        self._lock = threading.Lock()
        self._disarmed = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="lane-lost-exit", daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        poll = min(WATCH_S, max(self._grace_s / 4, 0.05))
        while not self._disarmed.wait(poll):
            if lost_overdue(self._fence.lost_at, self._monotonic(), self._grace_s):
                with self._lock:
                    if not self._disarmed.is_set():
                        self._overdue()
                return

    def disarm(self) -> None:
        with self._lock:
            self._disarmed.set()


def run_lane(ctx: Ctx, claim: LaneClaim, conn: Connection, open_conn: Callable[[], Connection],
             items: Sequence[Mapping[str, Any]], base: str, log: Callable[[str], None],
             stop_children: Callable[[], None], goal: str = "",
             stop_new_children: Callable[[], None] | None = None,
             kill_children: Callable[[], None] | None = None,
             exit_now: Callable[[int], None] = os._exit, lost_exit_s: float = LOST_EXIT_S) -> int:
    """Edge. Run the claimed phase as the module docstring says, its review judging it against `goal`; the exit code
    (`EXIT_*`). On every way out the run's worktrees, its own clone (under `<worktree_root>/<run>`, with the private
    refs it fetched), any private refs in the shared checkout, and its progress mark are removed. Once the claim is
    lost, `stop_children` stops every child the lane has, and `stop_new_children` (`Fence`'s `still_lost`) whatever
    check or build starts after that. A store gone silent (the fence's check missed its bound) abandons `conn` and
    every connection the lane opened, and any open still in flight (`open_within`), so nothing of the lane's waits on
    it; every later open fails at once. A lane that ends with its claim lost says so, and why, in its lost mark
    (`lost_path`), and whether any check read its lease first, which the worker reads to give back the attempt of a
    claim it still holds (`phase_pick.lost_refund`).

    A lane that lost its claim and is still at its work `lost_exit_s` later (a child that ignores TERM, a model call
    that never returns, a thread waiting on either) does not run on as nobody's: `kill_children` (`stop_children` when
    not given) kills its children that lead groups of their own (never its own git in the shared checkout), it
    writes its lost mark, and `exit_now(EXIT_LOST)` ends the process there and then, with nothing more written. What
    it leaves behind (its worktrees, its clone) the next lane on this machine sweeps (`_sweep_dead_clones`,
    `lane_rollup.sweep`). The watch is disarmed as the lane's own cleanup starts (`LostWatch.disarm`), so a slow
    cleanup is never killed."""
    mark = beat_path(ctx.runs_dir, ctx.run_id)
    opened: list[Connection] = [conn]
    opened_lock = threading.Lock()
    silent = threading.Event()
    silent_why: list[str] = []

    def open_tracked() -> Connection:
        c = open_within(open_conn, phase_pick.LANE_SOCKET_S, cancelled=silent)
        with opened_lock:
            opened.append(c)
            gone = silent.is_set()
        if gone:  # opened as the store was given up: given up too
            c.abandon(silent_why[0] if silent_why else "the store went silent")
        return c

    def abandon_all(why: str) -> None:
        with opened_lock:
            silent_why.append(why)
            silent.set()
            found = list(opened)
        for c in found:
            c.abandon(why)

    fence = Fence(open_conn, claim, log, stop_children, lambda n: write_beat(mark, n), still_lost=stop_new_children,
                  on_silent=abandon_all)
    phase_worktree = ctx.worktree_root / ctx.run_id / claim.phase / "_phase"
    lane_ctx = ctx
    def overdue() -> None:
        log(f"lane: the claim was lost {lost_exit_s:.0f}s ago ({fence.why}) and the lane has not ended; killing its "
            f"children and exiting {EXIT_LOST}")
        try:
            (kill_children or stop_children)()
        finally:
            write_lost(lost_path(ctx.runs_dir, ctx.run_id), fence.why, log, checked=fence.checked)
            exit_now(EXIT_LOST)

    watch = LostWatch(fence, overdue, lost_exit_s)
    held = _hold_run_lock(ctx)  # before the clone exists, so no sweep ever sees this run's clone unlocked
    try:
        if not fence.check():
            return EXIT_LOST
        fence.start()
        swept = lane_rollup.sweep(ctx.repo, ctx.worktree_root, ctx.run_id.rpartition("-")[0], ctx.run_id)
        if swept:
            log(f"lane: swept what {', '.join(swept)} left behind")
        dead = _sweep_dead_clones(ctx)
        if dead:
            log(f"lane: removed the clones of dead runs {', '.join(dead)}")
        lane_ctx = _own_clone(ctx, log)
        return _run(lane_ctx, claim, conn, fence, items, base, log, phase_worktree, open_tracked,
                    ctx if lane_ctx is not ctx else None, goal)
    finally:
        watch.disarm()  # first: the cleanup below, in the shared checkout too, is never killed
        fence.stop()
        if fence.lost.is_set():
            write_lost(lost_path(ctx.runs_dir, ctx.run_id), fence.why, log, checked=fence.checked)
        settle_pool(ctx, keep_worktrees=False)
        if phase_worktree.exists():
            remove_worktree(lane_ctx.repo, phase_worktree)
        shutil.rmtree(ctx.worktree_root / ctx.run_id, ignore_errors=True)
        lane_rollup.drop_refs(ctx.repo, ctx.run_id)
        mark.unlink(missing_ok=True)
        os.close(held)  # last: the folder it proved live is gone


def _run(ctx: Ctx, claim: LaneClaim, conn: Connection, fence: Fence, items: Sequence[Mapping[str, Any]], base: str,
         log: Callable[[str], None], phase_worktree: Path, open_conn: Callable[[], Connection],
         shared: Ctx | None = None, goal: str = "") -> int:
    tasks = phase_tasks(items, claim.phase)
    row = store_phases.get_row(conn, claim.initiative, claim.phase) or {}
    if row.get("kind") == initiative_review.KIND:
        return _run_initiative(ctx, claim, conn, fence, items, log, phase_worktree, open_conn, shared, goal, row)
    from harness.landing_store import get_record

    record = get_record(conn, claim.initiative) or {}
    found = _base(ctx.repo, ctx.run_id, base_candidates(str(row.get("base_ref") or ""), str(record.get("branch") or ""),
                                                       claim.initiative, base))
    if isinstance(found, str):
        log(f"lane: no base for {claim.phase}: {found}")
        return EXIT_FAILED
    base_branch, base_sha = found
    branch = str(row.get("branch") or "") or lane_rollup.branch_name(claim.initiative, claim.phase)
    tip, why = lane_rollup.fetch(ctx.repo, ctx.run_id, branch)
    if why:
        log(f"lane: {why}")
        return EXIT_FAILED
    tip = tip or base_sha
    ok, text = lane_rollup.log_since(ctx.repo, base_sha, tip)
    if not ok:
        log(f"lane: the phase branch's log could not be read: {text[:300]}")
        return EXIT_FAILED
    progress = lane_progress.read(text, claim.initiative, claim.phase)
    for sha in progress.ignored:
        log(f"lane: {sha[:12]} on {branch} is not a task commit of {claim.initiative}/{claim.phase}; ignored")
    budget = row.get("budget_usd")
    lane = Lane(ctx, claim, conn, fence, phase_worktree, branch, base_sha, {str(t["id"]): t for t in tasks}, log,
                open_conn, shared=shared, goal=goal, budget=float(budget) if isinstance(budget, int | float) else 0.0,
                # Only a revision phase's review reads the other phases' tasks for the operator's rulings (operator
                # ruling 2026-12-09, after initiative review rounds 5-7); every other phase reviews its own tasks.
                initiative_items=({str(t["id"]): t for t in initiative_tasks(items)}
                                  if is_revision_phase(claim.phase) else {}))
    try:
        _origin_progress(lane, tip)
        order = [str(t["id"]) for t in tasks]
        # Only what is left to build: the rounds are the review loop's (`review_loop.next`), episode by episode.
        nxt = lane_progress.resume_plan(order, list(progress.done), None, progress.revisions)
        log(f"lane: {claim.initiative}/{claim.phase} on {branch} from {base_branch}: "
            f"{len(progress.done)} of {len(order)} task(s) on the branch; next: {nxt.action}"
            + (f" {', '.join(nxt.tasks)}" if nxt.tasks else ""))
        ok, detail = lane_rollup.open_phase_worktree(ctx.repo, phase_worktree, tip)
        if not ok:
            log(f"lane: the phase worktree could not be opened at {tip[:12]}: {detail[:300]}")
            return EXIT_FAILED
        failed = _schedule(lane, task_dag(tasks), list(progress.done), ctx.max_parallel) if nxt.action == "build" else {}
        reviewed = None
        if smoke_due(failed, lane.stopping()):
            reviewed = _review_phase(lane)
    finally:
        lane.close()
    for task, why in sorted(failed.items()):
        log(f"lane: {task} not rolled up: {' '.join(why.split())[:300]}")
    if fence.lost.is_set():
        log(f"lane: the claim was lost ({fence.why}); nothing more was written or pushed")
    return exit_code(fence.lost.is_set(), sorted(failed), reviewed is not False)


def beat_path(runs_dir: Path, run_id: str) -> Path:
    """Pure. The lane's progress mark, beside its pidfile: the worker reads it (`worker.lane_stalled`)."""
    return runs_dir / f"{run_id}.lane-beat"


def lost_path(runs_dir: Path, run_id: str) -> Path:
    """Pure. The lane's lost mark, beside its progress mark: written when the lane ends with its claim lost, read and
    removed by the worker (`worker_ports.lane_facts`)."""
    return runs_dir / f"{run_id}.lane-lost"


def write_lost(path: Path, why: str, log: Callable[[str], None], *, checked: bool = False) -> None:
    """Edge. Write the lost mark, whole or not at all: `why`, and `checked`, whether a check read the claim's lease
    before the loss (`Fence.checked`), as one JSON object. A mark that cannot be written is said, not raised: the
    worker then counts the attempt, the safe side."""
    part = path.with_name(path.name + ".part")
    try:
        part.write_text(json.dumps({"why": " ".join(why.split()), "checked": checked}) + "\n", encoding="utf-8")
        os.replace(part, path)
    except OSError as exc:
        log(f"lane: the lost mark could not be written: {exc}")


def write_beat(path: Path, count: int) -> None:
    """Edge. Rewrite the progress mark with `count`, whole or not at all."""
    part = path.with_name(path.name + ".part")
    part.write_text(f"{count}\n", encoding="utf-8")
    os.replace(part, path)


def terminate_groups(pids: Sequence[int], groups_only: bool = False, sig: int = signal.SIGTERM) -> None:
    """Edge. TERM each of the lane's children and, for one that leads a process group of its own (a check runs in a
    session of its own), its whole group, so a shell's grandchildren stop too and nothing holds a pipe open. A child
    in the lane's own group is signalled alone: the lane's group is never signalled. With `groups_only`, only the
    children that lead a group of their own (the checks, the agents, a push), never one in the lane's group (a task
    thread's git, cleaning up the shared checkout). `sig` is SIGKILL for a lane past its `LOST_EXIT_S`."""
    for pid in pids:
        if groups_only:
            try:
                if os.getpgid(pid) != pid:
                    continue
            except ProcessLookupError:
                continue
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, sig)


def lanes_of(environ: Mapping[str, str]) -> int:
    """Pure. The lanes this machine runs, as a local launch states them (`COX_LANE_CAPACITY`); 1 when it states none."""
    text = environ.get(LANE_CAPACITY_VAR, "").strip()
    return int(text) if text.isdigit() and int(text) > 0 else 1


def threads_for(conn: Connection, worker: str, environ: Mapping[str, str]) -> int:
    """Edge. This lane's task threads: the worker's hosts row's `threads` (0 or none: the cores), split among the
    lanes the machine runs (`lanes_of`)."""
    return lane_plan.threads(store_phases.host_threads(conn, worker), os.cpu_count() or 1, lanes_of(environ))
