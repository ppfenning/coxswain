"""The lander: the worker that owns landing, apart from the chair's build tick.

It reads the land queue and performs two kinds of item. A `phase_merge` merges one built phase into its initiative
branch, locally: that is "phase complete". An `initiative_land` takes a whole initiative to its parent: refresh onto
the parent, gate checks, push, the ONE pull request, its checks (read once per pass, never waited on), the merge, and
the bookkeeping. No phase ever gets a pull request. A pass works one lane per repository, and first checks each
landing record against git (`reconcile`).

The decisions are pure functions (`land_step`, `phase_drift`, `lanes` and their helpers), tested on example inputs.

The lander is a script, not an agent, and it never edits code itself. What a phase merge does with a conflict depends on
the lane model its landing record was made under (`lane_model`, absent meaning the old one), so one pass handles both:

- the old model: a conflict or a red check is recorded on the item and sent back to build as a rectify task, the
  conflict committed, markers and all, on the phase branch (`_send_back`);
- the new model (`phase`): each phase is merged from origin's copy of its branch (`merge_source`), and a conflict is
  handed to the merge agent (`conflict_route`, `Ports.resolve_conflict`) in the merge's own scratch worktree. Its answer
  meets the same guard and level checks as any merge; only when it cannot settle the merge does the initiative hold,
  and the chair is told (`lander_hold`). The phase lane never merges into the initiative branch: the lander is the
  only merger.

Everything it does can be run again: each step reads what is already true (the record, the branch, the forge) before
it acts.

Every effect goes through `Ports`, so the whole worker runs in tests against a real repo, a real store and a fake forge.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from agent_tools import lander_empty, lander_hold, lander_pr, lander_review
from agent_tools.lander_base import (
    ConflictAsk,
    LandMeta,
    Outcome,
    Ports,
    Row,
    fetch_origin,
    ports_repo,
    publish_initiative,
    record_text,
)
from core import landing_record as lr
from core.jsontypes import is_mapping
from core.landing import (
    resolve_on_blocked,
)
from harness import landing_git as lg
from harness import landing_ops as ops
from harness import landing_store as ls
from harness import store_lease
from harness.phase_remote import Kind, fetched_ref, settle_diverged

LAND_CLAIM_SECONDS = 3600  # an initiative land waits on CI; its claim is renewed while it works
QUEUE_ALARM_SECONDS = 3600  # an item still open this long after it was queued is told to the chair, once
PERSON_GATE_NOTE = "the pull request is open and its merge waits for a person"
PREPARED_NOTE = "the pull request is open and waits for the rest of its batch"


# -- the pure core ------------------------------------------------------------------------------------------------

ConflictRoute = Literal["merge_agent", "rectify_task"]
MergeSource = Literal["origin", "local"]
# A new-model phase merge that cannot be made holds the initiative with a merge hold (`lander_hold`: `MERGE_HOLD`,
# `merge_hold`, `merge_held`, `hold_lifted`). Reconciliation keeps it; the sweep lifts it once origin's branch of that
# phase moves, an operator releases it, or its automatic retry comes due.


def conflict_route(lane_model: str) -> ConflictRoute:
    """Pure. Where a phase merge's conflict goes: the merge agent on the new model (`phase`), a rectify task built on
    the conflicted phase branch on the old one. Anything that is not the new model is the old one."""
    return "merge_agent" if lr.lane_model_of(lane_model) == lr.NEW_MODEL else "rectify_task"


def merge_source(lane_model: str) -> MergeSource:
    """Pure. Which copy of the phase branch a merge takes. The new model's phase is built on a worker and pushed, and
    nothing else writes it, so it is always origin's copy; the old model's is this clone's own branch, which the
    lander itself writes (a conflict committed for a rectify task)."""
    return "origin" if lr.lane_model_of(lane_model) == lr.NEW_MODEL else "local"


def source_ref(where: MergeSource, initiative: str, phase: str) -> str | None:
    """Pure. The ref a phase merge takes for `where`: origin's remote-tracking ref of the phase branch, or None for the
    local branch (`ops.merge_phase`'s own default)."""
    return f"refs/remotes/origin/{ops.phase_branch(initiative, phase)}" if where == "origin" else None


PHASE_GATE = "phase"  # the level gate with `.agent-checks`' `# level: phase` section (L2, #1307), as the lane runs it


def level_gate(lane_model: str) -> str:
    """Pure. The check gate a phase merge's level checks run. The old model runs `level` exactly as before levels
    (the cartridge's `level_checks`); the new model runs `PHASE_GATE`, the same gate with the phase-level section of
    the merged tree's `.agent-checks` added (`checks.for_level(..., "phase")`), the smoke its lane ran on the phase."""
    return PHASE_GATE if lr.lane_model_of(lane_model) == lr.NEW_MODEL else "level"


@dataclass(frozen=True)
class LandFacts:
    """What one land knows once its pull request is open. `checks` is one poll of the forge, `(state, detail)` with
    state `green`, `pending`, `rerun` or `failed`; None until it has been read."""

    url: str
    branch: str
    merged: bool = False  # the forge says the pull request has merged
    auto: bool = True  # gate `full`: the lander merges it, not a person
    prepare_only: bool = False  # a batch's first step: stop once the pull request is open
    stacked_on: str | None = None  # the layer below, while it has not landed
    has_ci: bool | None = None  # whether the branch carries CI the forge reports on; None until it has been read
    checks: tuple[str, str] | None = None  # state: green, pending, rerun, failed or error (unreadable past the limit)


@dataclass(frozen=True)
class LandStep:
    """What a land does next. `action`: finish (it merged), wait (left queued for the next pass), read_ci (ask
    whether the branch has CI, then decide again), poll (read the checks once, then decide again), merge, or
    send_back (red checks: an `integrate` task)."""

    action: str
    detail: str = ""
    note: str = ""  # an event to report on the way


def land_step(facts: LandFacts) -> LandStep:
    """Pure. The land's next step. Checks are read once per pass and never waited on: pending is `wait`."""
    if facts.merged:
        return LandStep("finish")
    if facts.stacked_on is not None:
        return LandStep("wait", f"{facts.url} is stacked on {facts.stacked_on}, which has not landed")
    if not facts.auto:
        return LandStep("wait", f"{PERSON_GATE_NOTE}: {facts.url}")
    if facts.prepare_only:
        return LandStep("wait", f"{PREPARED_NOTE}: {facts.url}")
    if facts.has_ci is None:
        return LandStep("read_ci")
    if not facts.has_ci:
        # A branch with no CI workflow has nothing the forge could ever report. Its checks are the gate checks
        # `_open_pr` ran on this branch before the push.
        return LandStep("merge", note=f"no CI on {facts.branch}: the gate checks run before the pull request opened are its checks")
    if facts.checks is None:
        return LandStep("poll")
    state, detail = facts.checks
    if state == "green":
        return LandStep("merge")
    if state == "pending":
        return LandStep("wait", f"checks on {facts.url} have not finished: {detail}")
    if state == "rerun":
        return LandStep("wait", f"checks on {facts.url} failed and were rerun once: {detail}")
    if state == "error":
        # Past the read limit it is not the change that is wrong but the reading (a token, the forge): the land waits,
        # and a person is told once (`tell_unreadable`). Failing it would only queue it again, every pass, unseen.
        return LandStep("wait", f"checks on {facts.url} cannot be read: {detail}")
    return LandStep("send_back", detail)


@dataclass(frozen=True)
class Drift:
    """One merged phase the initiative branch does not hold. `action`: remerge (its tip is here to merge again) or
    hold (it cannot be repaired here: a person decides)."""

    phase: str
    action: str
    reason: str
    tip: str = ""


def merged_entries(record: lr.LandingRecord) -> list[tuple[str, str, str]]:
    """Pure. (phase, tip, merge commit) for each phase the record says is merged, in natural order."""
    phases = record.get("phases") or {}
    found: list[tuple[str, str, str]] = []
    for phase in sorted(phases, key=lr.natural_key):
        entry = phases[phase] or {}
        if entry.get("state") == "merged":
            found.append((str(phase), str(entry.get("tip") or ""), str(entry.get("merge_sha") or "")))
    return found


def phase_drift(record: lr.LandingRecord, on_branch: Mapping[str, bool], known: Mapping[str, bool]) -> list[Drift]:
    """Pure. Each merged phase whose tip or merge commit the initiative branch does not hold, and what to do with it.

    `on_branch[sha]` says whether the branch holds a recorded sha; `known[sha]` whether this clone has the commit at
    all. A phase whose tip is here is merged again (a tip the branch already holds only moves the record). One whose
    tip is nowhere here, or that recorded no tip, is held with the reason."""
    branch = str(record.get("branch") or "")
    drifts: list[Drift] = []
    for phase, tip, merge in merged_entries(record):
        missing = [sha for sha in (tip, merge) if sha and not on_branch.get(sha, False)]
        if not missing:
            continue
        said = f"phase {phase} is recorded merged at {(merge or tip)[:12]}, but {branch} does not hold {missing[0][:12]}"
        if not tip:
            drifts.append(Drift(phase, "hold", f"{said}, and no phase tip is recorded to merge again"))
        elif on_branch.get(tip, False) or known.get(tip, False):
            drifts.append(Drift(phase, "remerge", f"{said}; its tip {tip[:12]} is merged again", tip))
        else:
            drifts.append(Drift(phase, "hold", f"{said}, and this clone has no copy of its tip {tip[:12]} to merge again"))
    return drifts


def moved_phases(record: lr.LandingRecord, origin_tips: Mapping[str, str], held: Mapping[str, bool],
                 settled: Mapping[str, bool]) -> list[Drift]:
    """Pure. Each phase the record says is merged whose branch on origin has moved to a tip the initiative branch does
    not hold: the phase was built again after its merge (a task rebuilt, a fix pushed), so it is merged again at
    origin's tip (`remerge`).

    `origin_tips[phase]` is the tip of the phase's branch on origin (absent: origin has none), `held[sha]` whether the
    initiative branch holds it, `settled[phase]` whether every task of the phase is settled (approved, done or
    dropped). A phase still being built is left until it is whole: its branch is moving."""
    branch = str(record.get("branch") or "")
    drifts: list[Drift] = []
    for phase, tip, merge in merged_entries(record):
        moved = origin_tips.get(phase, "")
        if not moved or held.get(moved, False) or not settled.get(phase, False):
            continue
        was = f" (recorded at {tip[:12]})" if tip and tip != moved else ""
        drifts.append(Drift(phase, "remerge", (
            f"phase {phase} is recorded merged at {(merge or tip)[:12]}, but its branch on origin is at {moved[:12]}{was}, "
            f"which {branch} does not hold; it is merged again"), moved))
    return drifts


def with_moved(drifts: Sequence[Drift], moved: Sequence[Drift]) -> list[Drift]:
    """Pure. `drifts` with each phase whose branch moved on origin judged by its moved tip instead: origin's newer tip
    is the one to merge, and a hold for a recorded tip that is gone no longer stands once the new one is here."""
    again = {d.phase for d in moved}
    return [*(d for d in drifts if d.phase not in again), *moved]


def kept_shas(record: lr.LandingRecord, phases: Sequence[str]) -> list[str]:
    """Pure. The recorded shas a repair must not drop: every one but those of the phases being repaired."""
    entries = record.get("phases") or {}
    doubt = {str(sha) for p in phases for sha in ((entries.get(p) or {}).get("tip"), (entries.get(p) or {}).get("merge_sha")) if sha}
    return [sha for sha in lr.recorded_shas(record) if sha not in doubt]


def unheld_shas(record: lr.LandingRecord, holds: Mapping[str, bool]) -> list[str]:
    """Pure. The tips and merge commits of the record's merged phases that the branch (per `holds`) does not hold."""
    return [sha for _, tip, merge in merged_entries(record) for sha in (tip, merge) if sha and not holds.get(sha, False)]


# The parts of a forge's error text that change from one read to the next: times, request ids, hashes, numbers.
_VARIABLE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?"  # a timestamp
    r"|\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"  # a uuid
    r"|\b[0-9A-Fa-f]+(:[0-9A-Fa-f]+)+\b"  # a request id like 9C1F:2B3A:1A2B3C4
    r"|\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{7,}\b"  # a hex id or a sha
    r"|\d+(\.\d+)?"  # any other number
)


def reason_key(reason: str) -> str:
    """Pure. A reason with its variable parts replaced by `#`, so the same failure read twice is the same reason."""
    return " ".join(_VARIABLE.sub("#", reason).split())


def tell_unreadable(memo: Mapping[str, object], state: str) -> tuple[dict[str, object], str | None]:
    """Pure. Checks unreadable past the limit (`error`) are told to a person once per commit and reason: the reason
    to tell, or None, and the memo that remembers it was told. The memo is fresh for a new commit (`land.poll_memo`).
    Reasons compare by `reason_key`, so a new request id or time in the same error is not news."""
    after = dict(memo)
    reason = str(after.get("unreadable") or "")
    if state != "error" or after.get("told") == reason_key(reason):
        return after, None
    return {**after, "told": reason_key(reason)}, reason


def held_after(held: lr.Hold | None, reason: str | None, now: str) -> tuple[lr.Hold | None, bool]:
    """Pure. The record's `held` once reconciliation found `reason` (None: the record and the branch agree), and
    whether that is news to tell: a new hold, a changed reason, or a hold lifted. An unchanged hold is not told twice."""
    old = str((held or {}).get("reason") or "")
    if reason is None:
        return None, bool(old)
    if reason == old:
        return lr.Hold(**(held or {})), False
    return {"reason": reason, "since": now}, True


UNREADABLE_KEY = "unreadable:"  # the lander_notices key prefix of a landing-record row that does not read


def unreadable_reason(found: lr.Unreadable) -> str:
    """Pure. What the chair is told about a landing-record row that does not read as a record."""
    return (f"the landing record of {found.initiative} cannot be read, so nothing of it merges or lands until the row "
            f"is repaired by hand: {found.why}")


def unreadable_notices(told: Mapping[str, str], unreadable: Sequence[lr.Unreadable]) -> tuple[list[lr.Unreadable], list[str]]:
    """Pure. (the rows to tell the chair about, the notice keys to forget). `told` is what was told already, key ->
    `reason_key` of the reason. A row is told once per stall: again only when its reason changes. A told row that
    reads again (or has gone) is forgotten, so its next stall is told as new."""
    now_bad = {f"{UNREADABLE_KEY}{u.initiative}": u for u in unreadable}
    tell = [u for key, u in now_bad.items() if told.get(key) != reason_key(unreadable_reason(u))]
    return tell, sorted(key for key in told if key.startswith(UNREADABLE_KEY) and key not in now_bad)


def without_unreadable(items: Sequence[Row], unreadable: Sequence[lr.Unreadable]) -> list[Row]:
    """Pure. The queue items a pass may work: none of an initiative whose landing record does not read. Its items stay
    queued as they are, for the pass that reads the row again."""
    bad = {u.initiative for u in unreadable}
    return [i for i in items if str(i["initiative"]) not in bad]


def without_retired(items: Sequence[Row], records: Sequence[lr.LandingRecord]) -> list[Row]:
    """Pure. The queue items a pass may work: none of a retired initiative. Retire drops what is queued, but an item
    queued after it (a phase merge) must still never move the initiative's branch or edit its record."""
    retired = {record_text(r, "initiative") for r in records if r.get("state") == "retired"}
    return [i for i in items if str(i["initiative"]) not in retired]


def pass_failure_notice(told: str | None, failure: str | None) -> tuple[str | None, str | None]:
    """Pure. (what is remembered as told, the reason to tell or None) after a pass that failed with `failure`, or
    succeeded (None). A failure is told once while it repeats; a different one is told; a pass that succeeds clears
    the memory, so the same failure coming back later is told again."""
    if failure is None:
        return None, None
    key = reason_key(failure)
    return key, None if told == key else failure


@dataclass(frozen=True)
class Lane:
    """One repository's work for a pass: the initiatives to reconcile and the queue items to perform."""

    repo: str
    initiatives: tuple[str, ...]
    items: tuple[Row, ...]


def lanes(records: Sequence[lr.LandingRecord], items: Sequence[Row], where: Mapping[str, str]) -> list[Lane]:
    """Pure. A pass's work split per repository, so one repository's slow checks never hold another's.

    `where[initiative]` is the repository that initiative lands in on this machine; an item of an initiative not in it
    goes by the repo it names. Lanes come in the order their first record or item does, and keep the queue's order."""
    order: list[str] = []
    initiatives: dict[str, list[str]] = {}
    queued: dict[str, list[Row]] = {}

    def lane_of(initiative: str, named: object) -> str:
        key = where.get(initiative) or str(named or "")
        if key not in initiatives:
            order.append(key)
            initiatives[key], queued[key] = [], []
        return key

    for record in records:
        initiative = record_text(record, "initiative")
        initiatives[lane_of(initiative, record.get("repo"))].append(initiative)
    for item in items:
        queued[lane_of(str(item["initiative"]), item.get("repo"))].append(item)
    return [Lane(key, tuple(initiatives[key]), tuple(queued[key])) for key in order]


def published(record: lr.LandingRecord) -> bool:
    """Pure. Whether the initiative's branch is the lander's to judge: assembled, or with a pull request open. Before
    that the host that builds it owns the branch, and a phase it has not pushed yet is not a phase lost. A pull request
    URL counts in any state, so an initiative sent back to build (`conflicted`) after its pull request opened is still
    judged: the open pull request must keep every phase merged before it."""
    return record.get("state") in ("assembled", "pr_open") or bool((record.get("pr") or {}).get("url"))


def live(record: lr.LandingRecord) -> bool:
    """Pure. A record the lander still works: not landed, not retired, and landing as an initiative (not per task, not an epic)."""
    return record.get("state") not in ("landed", "retired") and record.get("land_at") not in ("task", "epic")


def parent_ref_of(repo: Path, parent: str) -> str:
    """The parent as it stands on origin after a fetch, else the local branch (a repo with no origin)."""
    lg.git(repo, "fetch", "--quiet", "origin", parent)
    return f"origin/{parent}" if lg.rev(repo, f"refs/remotes/origin/{parent}") else parent


def _branch_tip(repo: Path, branch: str) -> str | None:
    """The commit `branch` is at: the local branch, else its copy on origin, else None."""
    ref = lg.branch_ref(repo, branch)
    return lg.rev(repo, ref) if ref else None


def _fetched_tip(ports: Ports, repo: Path, branch: str) -> str | None:
    """Edge. The commit `branch` is at once origin's copy is fetched, so a push from another machine is seen: the local
    branch is brought forward to origin's (`ports.fetch`), never moved back. None when the local branch diverged from
    origin's (nothing here can say which tip is the one to test) or the branch cannot be read."""
    if ports.fetch(repo, branch):
        return None
    return _branch_tip(repo, branch)


def ended_in_conflict(item: Row) -> bool:
    """Pure. Whether a land item is a failed `initiative_land` that a conflict with the parent ended.

    The conflict error is the one `_open_pr` writes: it starts "merging" and says "conflicted in"."""
    error = str(item.get("last_error") or "")
    return (item.get("kind") == ls.INITIATIVE_LAND and item.get("state") == "failed"
            and error.startswith("merging") and "conflicted in" in error)


def conflict_requeue(record: lr.LandingRecord, current_tip: str | None, parent_in_tip: bool = False, cleared: bool = False) -> bool:
    """Pure. A land that a conflict ended is tried again once its branch moves: any push, as the goal says.

    A record `recheck_conflicted` cleared (`cleared`) requeues whatever the tip. Otherwise the land requeues once the
    branch left the tip the conflict was met at (`conflict_tip`), or, with none kept, once it holds the parent
    (`parent_in_tip`). The tip rule does not wait on the record: a re-check that could not probe the merge leaves the
    record `conflicted`, and the row would stay failed for good. An unreadable branch never requeues."""
    if cleared:
        return True
    if not current_tip:
        return False
    seen = record.get("conflict_tip")
    return current_tip != seen if seen else parent_in_tip


def _level_checks(ports: Ports, repo: Path, record: lr.LandingRecord, phase: str,
                  source: str | None = None) -> lg.Checks | None:
    """Level checks for the merged tree, only when the merge joins the phase with work it has not seen. `source` is the
    ref the merge takes (None: the local phase branch); the gate is the record's model's (`level_gate`)."""
    if lg.is_ancestor(repo, record_text(record, "branch"), source or ops.phase_branch(record_text(record, "initiative"), phase)):
        return None
    gate = level_gate(lr.record_lane_model(record))
    return lambda tree: ports.checks(repo, tree, gate)


# -- the lander's copy of the initiative branch -------------------------------------------------------------------

BranchSource = Literal["local", "origin", "cut"]
ADOPT_HOLD = "its branch cannot be rebuilt on the lander's host: "  # the prefix of a hold `adopt_branch` sets, and lifts


def branch_source(local: bool, on_origin: bool) -> BranchSource:
    """Pure. Where this clone's copy of an initiative branch comes from, before anything merges into it.

    `local`: this clone has the branch, and it is used as it is (the fetch before it already brought it forward to
    origin's copy). `origin`: only origin has it, so origin's copy is brought here at its tip, never recreated.
    `cut`: no copy is anywhere this clone can see (the host that built it kept it local), so it is made here from the
    record (`reuse_point`, else the record's `base_sha`), never from wherever the parent is now."""
    if local:
        return "local"
    return "origin" if on_origin else "cut"


def reuse_point(record: lr.LandingRecord, holds: Mapping[str, frozenset[str]]) -> str | None:
    """Pure. The recorded merge commit a missing or stale copy of the branch is put at, so the commits the building
    host made are used as they are rather than merged again.

    `holds[sha]` is the set of recorded shas the merge commit `sha` contains; a merge commit this clone does not have
    is absent. A phase branch cut after earlier merges carries them, so after its fetch the building host's last merge
    is usually here. Of those here, the one that holds the most recorded shas (the latest phase on a tie). None when
    no recorded merge commit is here."""
    best: tuple[int, int, str] | None = None
    for order, (_, _, merge) in enumerate(merged_entries(record)):
        if merge and merge in holds and (best is None or (len(holds[merge]), order) > best[:2]):
            best = (len(holds[merge]), order, merge)
    return best[2] if best else None


@dataclass(frozen=True)
class Adopted:
    """What `adopt_branch` did. `wait` holds why the item must wait (None: the branch here holds the record);
    `held` is True when only a person can settle it: the record then carries the hold, told to the chair once."""

    events: tuple[str, ...] = ()
    wait: str | None = None
    held: bool = False


def adopt_branch(ports: Ports, repo: Path, initiative: str) -> Adopted:
    """Edge. Make this clone's initiative branch the one the record describes, and publish it when it had to change.

    Under the branch lease. A remote lane host cuts `init/<initiative>` and merges phases into it locally; with
    `push_initiative: at_pr` it never pushes it, so the lander's host has no copy, or a stale one. Here, in order:
    origin's copy (`branch_source`); else the building host's own merge commit, as a phase branch carried it here
    (`reuse_point`: the same commits, nothing merged again, nothing rewritten); else the record's `base_sha`. Every
    phase the record says is merged that the branch still lacks is then merged again from its phase branch, and its
    merge commit is rewritten on the record. A branch that changed is pushed at once, whatever `push_initiative` says,
    and the record is rewritten only once the push is taken: origin's copy is then the one every host shares, and a
    lane whose own copy diverged refuses to move it (`fetch_branch` says diverged) and leaves the merge to the lander.

    What only a person can settle (a recorded tip that is nowhere, a merge refused) puts everything back and holds the
    initiative: the chair is told once per reason (`held_after`), and the pass that succeeds lifts the hold. A hold set
    by reconciliation is left to reconciliation. A branch that already holds the record is left exactly as it is, and
    nothing is pushed."""
    record = ls.get_record(ports.conn, initiative)
    if record is None:
        return Adopted(wait=f"{initiative} has no landing record")
    hold = _held(record)
    if lr.holds_merges(hold) and not str((hold or {}).get("reason") or "").startswith(ADOPT_HOLD):
        return Adopted(wait=held_note(record))
    branch = record_text(record, "branch")
    lease = store_lease.acquire(ports.conn, ops.branch_lease(initiative), ports.worker, ports.now(), ops.CLAIM_SECONDS)
    if not lease.ok:
        return Adopted(wait=f"{lease.holder or 'another worker'} is moving {branch}")
    try:
        built = _rebuild(ports, repo, record, branch)
        if built.held:
            return _hold(ports, initiative, built)
        if built.wait is None and hold and str(hold.get("reason") or "").startswith(ADOPT_HOLD):  # adopt's own, only
            current = ls.get_record(ports.conn, initiative) or record
            ls.put_record(ports.conn, {**current, "held": None, "updated_at": ports.now()})
            return replace(built, events=(*built.events, f"{initiative}: {branch} holds its record here again; the hold is lifted"))
        return built
    finally:
        store_lease.release(ports.conn, ops.branch_lease(initiative), ports.worker, int(lease.epoch or 0))


def _rebuild(ports: Ports, repo: Path, record: lr.LandingRecord, branch: str) -> Adopted:
    """`adopt_branch`'s git, under the lease it holds."""
    initiative = record_text(record, "initiative")
    events: list[str] = []
    if diverged := ports.fetch(repo, branch):
        settled = settle_diverged(repo, branch, lr.recorded_shas(record))
        if settled.kind != Kind.RESET:
            # Different work under one name: only a person can say which is right. Held, and the chair told once.
            alarm = settled.kind == Kind.DIVERGED_CONTENT
            return Adopted(wait=f"{ADOPT_HOLD}{settled.detail}" if alarm else diverged, held=alarm)
        events.append(f"{initiative}: {settled.detail}")
    local, remote = lg.rev(repo, f"refs/heads/{branch}"), lg.rev(repo, f"refs/remotes/origin/{branch}")
    source = branch_source(local is not None, remote is not None)
    if source == "origin" and remote is not None:
        made, why = lg.git(repo, "branch", "--no-track", branch, remote)
        if not made:
            return Adopted(wait=f"cannot bring {branch} here from origin: {why}")
        events.append(f"{initiative}: {branch} brought here from origin at {remote[:12]}")
    start = local or remote
    if start is not None and not _local_drift(repo, record, branch):
        return Adopted(tuple(events))
    for phase, _, _ in merged_entries(record):  # each phase branch may carry the building host's own merge commits
        ports.fetch(repo, ops.phase_branch(initiative, phase))
    point = reuse_point(record, _holds(repo, record))
    if start is None:
        base = str(record.get("base_sha") or "")
        begin = point or (base if base and lg.rev(repo, base) else None)
        if begin is None:
            return Adopted(wait=f"{ADOPT_HOLD}no host pushed {branch}, and its base {base[:12]} is not in this clone", held=True)
        made, why = lg.git(repo, "branch", "--no-track", branch, begin)
        if not made:
            return Adopted(wait=f"cannot cut {branch}: {why}")
        kind = "the building host's own merge commit" if begin == point else "its recorded base"
        events.append(f"{initiative}: {branch} made here at {begin[:12]}, {kind}: no host had pushed it")
    elif point and point != start and lg.is_ancestor(repo, start, point):
        lg.git(repo, "update-ref", f"refs/heads/{branch}", point, start)
        events.append(f"{initiative}: {branch} brought forward to the building host's merge commit {point[:12]}")
    undo_to = local
    drifts = _local_drift(repo, record, branch)
    holds = [d.reason for d in drifts if d.action == "hold"]
    if holds:
        _undo(repo, branch, undo_to)
        return Adopted(wait=ADOPT_HOLD + "; ".join(holds), held=True)
    kept = kept_shas(record, [d.phase for d in drifts])
    tips: dict[str, str] = {}
    for drift in drifts:
        merged = lg.merge_into(repo, branch=branch, source=drift.tip, recorded=kept,
                               message=f"{initiative}: merge phase {drift.phase} (recorded merged on a host that kept {branch} local)")
        if not merged.ok:
            _undo(repo, branch, undo_to)
            if merged.status == "error":
                return Adopted(wait=f"{drift.reason}, but that merge could not be made here: {merged.detail}")
            return Adopted(wait=f"{ADOPT_HOLD}{drift.reason}, but that merge is refused here ({merged.status}): {merged.detail}",
                           held=True)
        tips[drift.phase] = merged.tip
    pushed, why = ports.forge.push(repo, branch)
    if not pushed:
        _undo(repo, branch, undo_to)
        return Adopted(wait=f"{branch} was rebuilt here but origin refused it: {why.splitlines()[0] if why else 'push failed'}")
    if tips:
        current = ls.get_record(ports.conn, initiative) or record
        for phase, tip in tips.items():
            current = lr.with_phase(current, phase, ports.now(), merge_sha=tip, repaired_at=ports.now())
        ls.put_record(ports.conn, current)
    events += [f"{initiative}: {d.reason}" for d in drifts]
    tip = lg.rev(repo, f"refs/heads/{branch}") or ""
    events.append(f"{initiative}: {branch} pushed to origin at {tip[:12]}; origin's copy is the one every host uses")
    return Adopted(tuple(events))


def _hold(ports: Ports, initiative: str, built: Adopted) -> Adopted:
    """Hold the initiative with `built`'s reason, and tell the chair only when the hold is news (`held_after`)."""
    current = ls.get_record(ports.conn, initiative)
    reason = str(built.wait)
    if current is not None:
        held, news = held_after(_held(current), reason, ports.now())
        if news:
            ls.put_record(ports.conn, {**current, "held": held, "updated_at": ports.now()})
            ports.notify("needs_chair", {"initiative": initiative, "reason": f"held: {reason}"})
    return built


def _holds(repo: Path, record: lr.LandingRecord) -> dict[str, frozenset[str]]:
    """For each recorded merge commit this clone has, the recorded shas it contains."""
    recorded = lr.recorded_shas(record)
    return {
        merge: frozenset(sha for sha in recorded if lg.is_ancestor(repo, sha, merge))
        for _, _, merge in merged_entries(record) if merge and lg.rev(repo, merge)
    }


def _local_drift(repo: Path, record: lr.LandingRecord, branch: str) -> list[Drift]:
    """The record's merged phases against this clone's copy of the branch."""
    ref = f"refs/heads/{branch}"
    shas = [sha for _, tip, merge in merged_entries(record) for sha in (tip, merge) if sha]
    on_branch = {sha: lg.is_ancestor(repo, sha, ref) for sha in shas}
    known = {sha: on_branch[sha] or lg.rev(repo, sha) is not None for sha in shas}
    return phase_drift(record, on_branch, known)


def _undo(repo: Path, branch: str, start: str | None) -> None:
    """Put this clone's branch back as `adopt_branch` found it: at `start`, or gone when it was not here."""
    if start is None:
        lg.git(repo, "branch", "-D", branch)
    else:
        lg.git(repo, "update-ref", f"refs/heads/{branch}", start)


def _adopt_or_wait(ports: Ports, repo: Path, initiative: str, ident: str) -> Outcome | list[str]:
    """The events of `adopt_branch`, or the outcome the item waits with. A hold is a wait: the chair has been told
    once, and the item stays queued for the pass that can settle it, so nothing is failed and retried in silence."""
    adopted = adopt_branch(ports, repo, initiative)
    if adopted.wait is None:
        return list(adopted.events)
    return Outcome("waiting", ident, adopted.wait, adopted.events)


# -- phase_merge --------------------------------------------------------------------------------------------------

def merge_phase(ports: Ports, initiative: str, phase: str) -> Outcome:
    """Merge one built phase into its initiative branch and settle what follows from it.

    The record's lane model decides the source and the conflict path: the old model merges this clone's phase branch
    and sends a conflict back as a rectify task (`_send_back`); the new model merges origin's copy, gives a conflict to
    the merge agent, and holds the initiative when the merge cannot be made (`_hold_phase`)."""
    ident = ls.item_id(ls.PHASE_MERGE, initiative, phase)
    record = ls.get_record(ports.conn, initiative)
    if record is None:
        return Outcome("skipped", ident, f"{initiative} has no landing record")
    repo, tasks = ports_repo(ports, record), ports.tasks(initiative)
    model = lr.record_lane_model(record)
    source = source_ref(merge_source(model), initiative, phase)
    # The phase was built on another host as often as not: its branch, and the initiative's, come from origin first.
    diverged = ports.fetch(repo, ops.phase_branch(initiative, phase))
    if source is not None:
        # The new model merges origin's copy, whatever this clone's own copy says: only the lane writes the phase.
        diverged = fetch_origin(repo, ops.phase_branch(initiative, phase))[1] or None
    if diverged:
        return Outcome("waiting", ident, diverged)
    # The initiative branch may exist only on the lane host that built the phases before this one.
    adopted = _adopt_or_wait(ports, repo, initiative, ident)
    if isinstance(adopted, Outcome):
        return adopted
    refused = _empty_phase(ports, repo, initiative, phase, tasks, source)
    if refused is not None:
        return Outcome("waiting", ident, refused, tuple(adopted))

    if source is not None and lg.rev(repo, source) is None:
        return Outcome("waiting", ident, f"origin has no {ops.phase_branch(initiative, phase)}: on the {model} model "
                                         "a phase merges from origin's copy, once its lane has pushed it", tuple(adopted))
    pushed_note: list[str] = []

    def publish(branch: str) -> str | None:
        # Every merge is pushed, whatever `push_initiative` says, and before it is recorded (`ops.after_push`): origin's
        # copy is the one every lane builds on. The forge pushes first (Forgejo's wait for the server to show the
        # branch is kept); a forge that keeps the branch local (the local forge) is followed by a plain git push. An
        # open new-model pull request is made a draft first, under the same lease: refused, nothing is pushed.
        refused, drafted = lander_pr.draft_before_push(ports, repo, initiative)
        why = refused or publish_initiative(ports, repo, branch)
        pushed_note.extend(drafted if why is None else [])
        if why is None and lg.git(repo, "remote", "get-url", "origin")[0]:
            tip = lg.rev(repo, f"refs/heads/{branch}") or ""
            pushed_note.append(f"{branch} pushed to origin at {tip[:12]} before phase {phase} was recorded merged")
        return why

    agent = conflict_route(model) == "merge_agent"
    # The new model's merge (the agent, then the gate) can outlive the branch lease: it is renewed on this clock while
    # the merge runs, and once more before the push (`ops.merge_phase`). The old model keeps the lease as of `now`.
    done = ops.merge_phase(ports.conn, repo, initiative=initiative, phase=phase, tasks=tasks, worker=ports.worker,
                           now=ports.now(), checks=_level_checks(ports, repo, record, phase, source),
                           fetch=lambda branch: ports.fetch(repo, branch), publish=publish, source=source,
                           resolve=_resolver(ports, record, phase, source) if agent and source else None,
                           clock=ports.now if agent else None)
    if done.status in ("busy", "not_ready"):
        return Outcome("waiting", ident, done.detail)
    if done.status == "error":
        return Outcome("failed", ident, done.detail)
    if done.status == "conflicted":
        if agent:
            tip = done.tip or lg.rev(repo, source or "") or ""  # the tip the merge took
            return Outcome("failed", ident, done.detail, tuple(_hold_phase(ports, record, phase, done, tip)))
        return Outcome("failed", ident, done.detail, tuple(_send_back(ports, record, phase, done)))
    events = [*adopted, f"phase {phase} of {initiative} merged into {record_text(record, 'branch')}"]
    _forget_retry(ports, initiative)
    if done.resolved_by:
        events.append(f"phase {phase} of {initiative}: its conflict in {record_text(record, 'branch')} was resolved by {done.resolved_by}")
    for task in done.merged_tasks:
        ports.mark_merged(initiative, task, done.merge_sha)
    events += pushed_note if done.status == "merged" else []
    if done.assembled and ls.enqueue(ports.conn, ls.INITIATIVE_LAND, initiative, repo=str(record.get("repo") or ""),
                                     parent=str(record.get("parent") or ""), now=ports.now(), reason="last phase merged"):
        events.append(f"{initiative} is assembled: queued to land on {record.get('parent')}")
    return Outcome("done", ident, events[len(adopted)], tuple(events))


def _phase_states(ports: Ports, initiative: str) -> dict[str, str] | None:
    """Each phase's state, by its record and tasks; None when the initiative has no record or has landed."""
    record = ls.get_record(ports.conn, initiative)
    if record is None or record.get("state") == "landed":
        return None
    return lr.phase_states(record, ports.tasks(initiative))


def _empty_phase(ports: Ports, repo: Path, initiative: str, phase: str, tasks: Sequence[Row],
                 merged_from: str | None = None) -> str | None:
    """Edge. The refusal of a built phase whose branch carries nothing (`lander_empty`), told to the chair once; None
    when it carries a change, or is not waiting to merge. It is judged against the parent (main), as a branch of only
    merges holds nothing beyond it, and against the initiative branch it merges into, which may hold earlier phases.
    `merged_from` is the ref the merge will take (`source_ref`), when it is not this clone's own phase branch."""
    record = ls.get_record(ports.conn, initiative)
    source = merged_from or lg.branch_ref(repo, ops.phase_branch(initiative, phase))
    if record is None or source is None or lr.phase_state(record, phase, tasks) not in ("built", "queued"):
        ls.forget(ports.conn, lander_empty.empty_key(initiative, phase))  # not waiting to merge: no refusal stands
        return None
    branch, parent = record_text(record, "branch"), record_text(record, "parent")
    # The parent as this clone last fetched it: the land fetches it again before anything is opened.
    known_parent = f"refs/remotes/origin/{parent}" if lg.rev(repo, f"refs/remotes/origin/{parent}") else parent
    targets = [lander_empty.Target(known_parent, parent, held="empty"),
               lander_empty.Target(f"refs/heads/{branch}", branch, held="own")]
    return lander_empty.refuse_empty(ports.conn, ports.notify, ports.now(), repo, initiative=initiative, source=source,
                                     targets=targets, tasks=tasks, phase=phase)


def _resolver(ports: Ports, record: lr.LandingRecord, phase: str, source: str) -> lg.Resolve:
    """The new model's resolver for `lg.merge_into`: the conflicted merge in its scratch, put to the merge agent."""
    initiative, branch = record_text(record, "initiative"), record_text(record, "branch")
    return lambda scratch, paths: ports.resolve_conflict(ConflictAsk(initiative, phase, branch, source, scratch, paths))


def _hold_phase(ports: Ports, record: lr.LandingRecord, phase: str, done: ops.PhaseMerge, tip: str) -> list[str]:
    """A new-model phase merge the merge agent could not settle (or whose answer failed the guard or the level
    checks): no rectify task, no commit on the phase branch, which is the lane's. The initiative holds, with why, its
    cause and how many times this merge was tried (`lander_hold.next_hold`). A review hold (D2) it is set over is kept
    beside it (`lander_hold.beside_review`), as a drift is. The chair is told when that is news
    (`lander_hold.told_now`); the sweep lifts the hold (`_lift_merge_hold`)."""
    initiative = record_text(record, "initiative")
    current = ls.get_record(ports.conn, initiative) or record
    held = _held(current)
    review = lander_hold.is_review_hold(held)  # D2's review hold is kept beside the merge hold, never taken over
    prior = held if lander_hold.is_merge_hold(held) and not review else current.get("retried")
    cause = lander_hold.merge_cause(done.cause, done.unsettled, done.detail)
    hold = lander_hold.beside_review(lander_hold.next_hold(prior, phase, tip, done.detail, ports.now(), cause), held)
    if held and not lander_hold.is_merge_hold(held):
        hold["drift"] = str(held.get("reason") or "")  # a drift hold set meanwhile is kept beside it
    elif held and held.get("drift"):
        hold["drift"] = str(held.get("drift"))
    reason = str(hold.get("reason") or "")
    same = prior is not None and reason_key(reason) == reason_key(str(prior.get("reason") or ""))
    news = lander_hold.told_now(prior, hold, same)
    said = f"phase {phase} of {initiative} is held ({cause}, attempt {hold.get('attempts')}): {reason}"
    ls.put_record(ports.conn, {**current, "held": hold, "retried": None, "updated_at": ports.now()})
    if not news:
        return [said]
    spent = " (its automatic retries are spent)" if lander_hold.retries_spent(hold) else ""
    ports.notify("needs_chair", {"initiative": initiative, "phase": phase, "reason": f"held: {reason}{spent}"})
    return [said, f"{initiative}: the chair has been told"]


def _send_back(ports: Ports, record: lr.LandingRecord, phase: str, done: ops.PhaseMerge) -> list[str]:
    """A phase merge that conflicted or failed its checks goes back to build as a rectify task in that phase.

    The conflicted merge is committed on the phase branch first, markers and all: a builder returns a patch, so the
    conflict has to be in the tree it starts from, and everything the phase already built stays where it is."""
    initiative, branch = record_text(record, "initiative"), record_text(record, "branch")
    repo = ports_repo(ports, record)
    if done.cause == "guard":
        ports.notify("needs_chair", {"initiative": initiative, "phase": phase, "reason": done.detail})
        return [f"phase {phase} of {initiative}: {done.detail}"]
    if done.cause == "conflict":
        marked = lg.conflict_commit(repo, branch=ops.phase_branch(initiative, phase), source=branch,
                                    message=f"{initiative}: merge {branch} into phase {phase} (conflicted, to rectify)")
        if marked.status == "error":
            ports.notify("needs_chair", {"initiative": initiative, "phase": phase, "reason": marked.detail})
            return [f"phase {phase} of {initiative}: could not prepare the rectify base: {marked.detail}"]
        title = f"Rectify phase {phase}: resolve its merge with {branch}"
        body = ops.rectify_body(branch, phase, done.paths, "")
    else:
        title = f"Rectify phase {phase}: its checks fail once merged with {branch}"
        merged = lg.merge_into(repo, branch=ops.phase_branch(initiative, phase), source=branch,
                               message=f"{initiative}: merge {branch} into phase {phase}")
        if not merged.ok:
            ports.notify("needs_chair", {"initiative": initiative, "phase": phase, "reason": merged.detail})
            return [f"phase {phase} of {initiative}: could not prepare the rectify base: {merged.detail}"]
        body = ops.rectify_body(branch, phase, (), done.detail)
    task = ports.file_rectify(initiative, phase, title, body)
    if task is None:
        ports.notify("needs_chair", {"initiative": initiative, "phase": phase, "reason": done.detail})
        return [f"phase {phase} of {initiative} is conflicted and no rectify task could be filed: {done.detail}"]
    return [f"phase {phase} of {initiative} sent back to build: rectify task {task} ({done.detail})"]


# -- initiative_land ----------------------------------------------------------------------------------------------

def first_land_on_parent(claimed: Sequence[Row], held: Collection[str], alive: Callable[[str], bool], mine: Row,
                         now: str) -> str | None:
    """Pure. The initiative whose land goes before `mine` on this parent of this repo, or None.

    It goes first when its claim is live at `now` and was made earlier (by `claimed_at`, then id). A land whose
    initiative is in `held`, or whose `claimed_by` is not `alive`, never goes first: a hold keeps it from landing
    and a dead claimant will not, so waiting behind either waits for nothing."""
    ahead = [
        other for other in claimed
        if other["kind"] == ls.INITIATIVE_LAND and other["repo"] == mine["repo"] and other["parent"] == mine["parent"]
        and other["id"] != mine["id"] and str(other["initiative"]) not in held and alive(str(other["claimed_by"]))
        and str(other["lease_until"]) >= now
        and (str(other["claimed_at"]), str(other["id"])) < (str(mine["claimed_at"]), str(mine["id"]))
    ]
    first = min(ahead, key=lambda o: (str(o["claimed_at"]), str(o["id"])), default=None)
    return None if first is None else str(first["initiative"])


def dead_claims(claimed: Sequence[Row], alive: Callable[[str], bool], own: str) -> list[Row]:
    """Pure. The claimed lands whose claimant is neither `alive` nor `own`: their lander is gone, so each is let go."""
    return [i for i in claimed if i["kind"] == ls.INITIATIVE_LAND and str(i["claimed_by"]) != own
            and not alive(str(i["claimed_by"]))]


def _operator_hold(meta: Mapping[str, object]) -> str | None:
    """Pure. The reason of an operator hold (`cox route hold` writes `held: true` and `hold_reason`), else None."""
    own = meta.get("initiative")
    if not is_mapping(own) or str(own.get("held")).lower() != "true":
        return None
    return str(own.get("hold_reason") or "held by the operator")


def _hold_note(ports: Ports, initiative: str) -> str | None:
    """Why this initiative's land cannot land: a hold on its landing record, else an operator hold. None when neither.
    A missing or unreadable record is not a hold."""
    try:
        record = ls.get_record(ports.conn, initiative)
    except ls.UnreadableRecord:
        record = None
    if record is not None and _held(record):
        return held_note(record)
    reason = _operator_hold(ports.meta(initiative))
    return None if reason is None else f"{initiative} is held: {reason}"


def _other_land_on_parent(ports: Ports, mine: Row) -> str | None:
    """Another initiative land holding the same parent branch of the same repo, claimed before this one: it goes first."""
    claimed = ls.list_items(ports.conn, states=("claimed",))
    held = {str(i["initiative"]) for i in claimed if i["kind"] == ls.INITIATIVE_LAND and _hold_note(ports, str(i["initiative"]))}
    return first_land_on_parent(claimed, held, ports.worker_alive, mine, ports.now())


def release_held_claims(ports: Ports, initiatives: Collection[str]) -> list[str]:
    """Hand back to `queued` each claimed land of these initiatives that is held (its record or the operator), so a
    claim on a land that cannot land is not renewed and nothing waits behind it. One log line per claim released."""
    lines: list[str] = []
    for item in ls.list_items(ports.conn, states=("claimed",)):
        if item["kind"] != ls.INITIATIVE_LAND or str(item["initiative"]) not in initiatives:
            continue
        note = _hold_note(ports, str(item["initiative"]))
        if note is not None and ls.release(ports.conn, str(item["id"]), str(item["claimed_by"]), now=ports.now(), error=note):
            lines.append(f"{item['id']}: released its claim: {note}")
    return lines


def release_dead_claims(ports: Ports, initiatives: Collection[str]) -> list[str]:
    """Hand back to `queued` each claimed land of these initiatives whose lander process is gone, on this pass and not
    when its lease runs out. One log line per claim released."""
    claimed = [i for i in ls.list_items(ports.conn, states=("claimed",)) if str(i["initiative"]) in initiatives]
    lines: list[str] = []
    for item in dead_claims(claimed, ports.worker_alive, ports.worker):
        why = f"{item['claimed_by']} is no longer running"
        if ls.release(ports.conn, str(item["id"]), str(item["claimed_by"]), now=ports.now(), error=why):
            lines.append(f"{item['id']}: released its claim: {why}")
    return lines


def land_initiative(ports: Ports, initiative: str, *, merge: bool = True, refresh_when_behind: bool = True) -> Outcome:
    """Take one assembled initiative to its parent. Safe to run again at any point.

    A batch drives it in two steps. `merge=False` stops once the pull request is open on a refreshed branch (the
    outcome is `waiting`, with `PREPARED_NOTE`). `refresh_when_behind=False` then merges it as it stands: the batch
    has already checked the members together on the parent, so a parent that moved by a sibling of the batch is not
    a reason to refresh and wait for the checks again."""
    ident = ls.item_id(ls.INITIATIVE_LAND, initiative)
    now = ports.now()
    if not ls.claim(ports.conn, ident, ports.worker, now=now, lease_until=ops.later(now, LAND_CLAIM_SECONDS)):
        return Outcome("waiting", ident, "another worker holds this land")

    def close(status: str, detail: str, events: Sequence[str] = ()) -> Outcome:
        if status == "done":
            ls.finish(ports.conn, ident, ports.worker, now=ports.now())
        elif status == "waiting":
            ls.release(ports.conn, ident, ports.worker, now=ports.now(), error=detail)
        else:
            ls.fail(ports.conn, ident, ports.worker, now=ports.now(), error=detail)
        return Outcome(status, ident, detail, tuple(events))

    # An operator hold lives in the initiative file, never on the landing record, so `_held(record)` below cannot see it.
    if (operator_hold := _operator_hold(ports.meta(initiative))) is not None:
        return close("waiting", f"{initiative} is held: {operator_hold}")
    record = ls.get_record(ports.conn, initiative)
    if record is None:
        return close("failed", f"{initiative} has no landing record")
    events: list[str] = []
    if record.get("state") != "landed" and not (record.get("pr") or {}).get("url"):
        # Assembled on a lane host that kept the branch local: the lander's copy is made from the record first.
        adopted = _adopt_or_wait(ports, ports_repo(ports, record), initiative, ident)
        if isinstance(adopted, Outcome):
            return close(adopted.status, adopted.detail, adopted.events)
        events += adopted
        record = ls.get_record(ports.conn, initiative) or record
    gate: lander_review.Decision | None = None
    url = str((record.get("pr") or {}).get("url") or "")
    if lr.record_lane_model(record) == lr.NEW_MODEL and record.get("state") != "landed" and not (
            url and ports.forge.pr_merged(ports_repo(ports, record), record_text(record, "branch"))[0]):
        # D2: the new model's pull request opens only on the initiative review's approval and a suite passed at the
        # tip; once open, it lands only at a head the suite passed at, and is a draft while it is not (wait for fresh).
        tip = lander_pr.gate_tip(ports_repo(ports, record), record_text(record, "branch"))
        if tip is None:
            return close("waiting", f"origin's {record_text(record, 'branch')} could not be read for its gate", events)
        record, gate, gate_events = lander_review.settle(ports.conn, record, tip, ports.now(), ports.notify)
        events += gate_events + (lander_pr.mark_open_pr(ports, initiative, gate, tip) if url and gate.gate != "open" else [])
    if _held(record):
        return close("waiting", held_note(record), events)
    record, stack_events, below, unknown = _restack(ports, record)
    if unknown is not None:
        return close("waiting", unknown, [*events, *stack_events])
    first = _other_land_on_parent(ports, ls.get_item(ports.conn, ident) or {})
    if first is not None:
        return close("waiting", f"{first} is landing on {record.get('parent')} first")
    tasks = ports.tasks(initiative)
    state = lr.initiative_state(record, tasks)
    if state == "landed":
        return close("done", f"{initiative} already landed", _finish_landed(ports, record, tasks, None))
    if state not in ("assembled", "pr_open"):
        return close("waiting", f"{initiative} is {state}, not assembled")
    if gate is not None and gate.gate != "open":
        return close("waiting", f"the pull request waits: {gate.reason}", events)
    repo, branch, parent = ports_repo(ports, record), record_text(record, "branch"), record_text(record, "parent")
    meta = ports.meta(initiative)
    events += stack_events
    auto = str(meta.get("gate") or "full") == "full"
    stacked = bool(meta.get("epic_stack"))
    merged, _ = ports.forge.pr_merged(repo, branch) if (record.get("pr") or {}).get("url") else (False, "")
    parent_ref = parent_ref_of(repo, parent) if not merged else parent
    # A branch the parent already holds has nothing of its own while no pull request is open; once one is, it is a
    # merge that happened (the local forge fast-forwards) and the land finishes as it is.
    target = lander_empty.Target(parent_ref, parent, held="merged" if (record.get("pr") or {}).get("url") else "empty")
    if not merged and (refused := lander_empty.refuse_empty(
            ports.conn, ports.notify, ports.now(), repo, initiative=initiative, targets=[target],
            source=lg.branch_ref(repo, branch) or f"refs/heads/{branch}", tasks=tasks)):
        # Nothing to open, refresh or merge: the item waits, and the chair has been told once which tasks lack commits.
        return close("waiting", refused, events)
    # An open pull request the lander itself will merge is refreshed when its parent has moved under it. One that
    # waits for a person is left as that person last saw it.
    behind = (auto and refresh_when_behind and not merged
              and (lg.ahead_behind(repo, branch, parent_ref) or (0, 0))[1] > 0)
    if not merged and (state == "assembled" or not (record.get("pr") or {}).get("url") or behind):
        opened = _open_pr(ports, record, tasks, meta, repo, branch, parent, lander_review.pr_note(gate) if gate else "",
                          gate.tip if gate is not None else "")
        if isinstance(opened, Outcome):
            moved = ls.get_record(ports.conn, initiative) or record  # a refresh of an open pull request: stale now
            head = str((moved.get("review_tip") or {}).get("tip") or "")
            stale = lander_pr.mark_open_pr(ports, initiative, gate, head) if url and gate and opened.status == "waiting" and head else []
            return close(opened.status, opened.detail, [*opened.events, *stale])
        record, new_events = opened
        events += new_events
    elif url and gate is not None:
        events += lander_pr.mark_open_pr(ports, initiative, gate, gate.tip)  # fresh at its head: ready again
    url = str((record.get("pr") or {}).get("url") or "")
    if not merged:
        merged, _ = ports.forge.pr_merged(repo, branch)
    facts = LandFacts(url=url, branch=branch, merged=merged, auto=auto, prepare_only=not merge, stacked_on=below)
    step = land_step(facts)
    while step.action in ("read_ci", "poll"):
        facts = (replace(facts, has_ci=ports.forge.has_ci(repo, branch)) if step.action == "read_ci"
                 else replace(facts, checks=_poll_checks(ports, repo, initiative, branch)))
        step = land_step(facts)
    if step.note:
        events.append(step.note)
    if step.action == "wait":
        return close("waiting", step.detail, events)
    if step.action == "send_back":
        return close("failed", f"checks failed on {url}: {step.detail}",
                     [*events, *_send_back_initiative(ports, record, "checks", step.detail)])
    if step.action == "merge":
        unheld = _unheld_at_merge(repo, ls.get_record(ports.conn, initiative) or record) or (
            lander_review.head_moved(gate.tip, lander_pr.gate_tip(repo, branch)) if gate is not None else "")
        if unheld:
            return close("waiting", unheld, events)
        # Into an epic branch an initiative merges with a merge commit, so the layers above it retarget cleanly; the
        # squash happens once, from the epic branch to its parent. On the new model the merge is pinned to the head the
        # suite passed at (`head_sha`): the forge refuses it once the head is anything else.
        merging: dict[str, object] = {"kind": "merge", "squash": not stacked, "delete_branch": True, "branch": branch,
                                      "default_branch": parent, "subject": str((record.get("pr") or {}).get("title") or initiative)}
        ok, detail = ports.forge.merge(repo, {**merging, "head_sha": gate.tip} if gate is not None and gate.tip else merging)
        if not ok:
            return close("failed", f"merge of {url} failed: {detail}", events)
        events.append(f"merged {url} into {parent}")
    events += _finish_landed(ports, record, tasks, url)
    return close("done", f"{initiative} landed on {parent}", events)


def _held(record: lr.LandingRecord) -> lr.Hold | None:
    """Pure. The hold the record carries (`reason`, `since`), or None; `record_from_store` has checked its shape."""
    return record.get("held") or None


def held_note(record: lr.LandingRecord) -> str:
    """Pure. Why a held initiative waits, for its queue item."""
    hold = _held(record) or {}
    drift = f"; and {hold.get('drift')}" if hold.get("drift") else ""
    return f"{record.get('initiative')} is held: {hold.get('reason') or 'its record and its branch disagree'}{drift}"


def _poll_checks(ports: Ports, repo: Path, initiative: str, branch: str) -> tuple[str, str]:
    """Read the branch's checks once. What the poll keeps between passes (failed reads in a row, the reruns made of
    this commit) goes on the record as `checks_poll`, so the bounds hold across passes and a rerun is made once."""
    current = ls.get_record(ports.conn, initiative) or {}
    stored = current.get("checks_poll")
    state, detail, memo = ports.forge.poll_checks(repo, ref=branch, memo=stored if is_mapping(stored) else None)
    memo, tell = tell_unreadable(memo, state)
    if current and memo != stored:
        ls.put_record(ports.conn, {**current, "checks_poll": memo, "updated_at": ports.now()})
    if tell is not None:
        ports.notify("needs_chair", {"initiative": initiative,
                                     "reason": f"the checks of {branch} at {str(memo.get('head') or '')[:12]} cannot be read: {tell}"})
    return state, detail


def _unheld_at_merge(repo: Path, record: lr.LandingRecord) -> str | None:
    """The guard right before the merge: why it waits, when the branch that would merge (origin's, else this clone's
    for a forge that merges locally) lacks a commit the record says a phase merged with. None when it holds them all."""
    branch = record_text(record, "branch")
    origin_ref, unreadable = fetch_origin(repo, branch)
    if unreadable:
        return f"origin's {branch} could not be read before the merge: {unreadable}"
    ref = origin_ref or f"refs/heads/{branch}"
    shas = [sha for _, tip, merge in merged_entries(record) for sha in (tip, merge) if sha]
    missing = unheld_shas(record, {sha: lg.is_ancestor(repo, sha, ref) for sha in shas})
    if not missing:
        return None
    name = ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")
    return f"{name} lacks recorded commit(s) {', '.join(s[:12] for s in missing)}: the merge waits until it holds them"


def stack_unread_note(initiative: str, parent: str, below: lr.Unreadable) -> str:
    """Pure. Why a land waits on a layer below whose landing record does not read."""
    return (f"{initiative} is stacked on {parent}, and the landing record of {below.initiative}, which may be that "
            f"layer, cannot be read ({below.why}): whether it has landed is unknown, so the land waits")


def _restack(ports: Ports, record: lr.LandingRecord) -> tuple[lr.LandingRecord, list[str], str | None, str | None]:
    """The stack step of a land. (the record, events, the initiative this one is still stacked on or None, why the
    layer below is unknown or None).

    When the record's parent is another initiative's branch, that initiative is the layer below. While it has not
    landed this one waits on it. Once it has, this one moves down onto that initiative's own parent: the record's
    parent changes, the open pull request is retargeted, and the new parent is merged forward by the ordinary
    refresh. Nothing is rebased. A layer below whose landing record does not read (`lr.layer_below`) is unknown: the
    land waits, and nothing is written."""
    parent = str(record.get("parent") or "")
    table = ls.list_records(ports.conn)
    # Only a row that names no branch needs the epic's settings to be judged; the others never read them.
    initiative = record_text(record, "initiative")
    meta: LandMeta = ports.meta(initiative) if any(not u.branch for u in table.unreadable) else {}
    epic_branch = meta.get("epic_branch")
    below = lr.layer_below(record, table, stacked=bool(meta.get("epic_stack")),
                           epic_branch=str(epic_branch) if epic_branch else None)
    if below is None:
        return record, [], None, None
    if isinstance(below, lr.Unreadable):
        return record, [], None, stack_unread_note(initiative, parent, below)
    if below.get("state") != "landed":
        return record, [], record_text(below, "initiative"), None
    new_parent, initiative = str(below.get("parent") or ""), record_text(record, "initiative")
    retargeted = False
    if (record.get("pr") or {}).get("url"):
        repo, branch = ports_repo(ports, record), record_text(record, "branch")
        if not ports.forge.pr_merged(repo, branch)[0]:
            ok, why = ports.forge.retarget(repo, branch, new_parent)
            if not ok:
                note = f"{initiative}: pull request not retargeted to {new_parent}: {why}"
                return record, [note], None, note
            retargeted = True
    updated: lr.LandingRecord = {**record, "parent": new_parent, "updated_at": ports.now()}
    pr = updated.get("pr")
    if pr is not None:
        updated["pr"] = {**pr, "base": new_parent}
    ls.put_record(ports.conn, updated)
    events = [f"{initiative}: {record_text(below, 'initiative')} landed; its parent is now {new_parent}"]
    if retargeted:
        events.append(f"{initiative}: pull request retargeted to {new_parent}")
    return updated, events, None, None


def land_epics(ports: Ports) -> list[str]:
    """With `epic_stack` on, open the epic branch's one pull request once every member initiative has landed.

    The epic's record is kept under `epic:<id>`. The pull request is opened once and left for the gate that merges it."""
    events: list[str] = []
    by_epic: dict[str, list[lr.LandingRecord]] = {}
    table = ls.list_records(ports.conn)
    for record in table.records:
        epic_id = record.get("epic")
        if epic_id and not record_text(record, "initiative").startswith("epic:"):
            by_epic.setdefault(str(epic_id), []).append(record)
    unread = [(u, _filed_epic(ports, u)) for u in table.unreadable if not u.initiative.startswith("epic:")]
    for epic, members in sorted(by_epic.items()):
        key = f"epic:{epic}"
        if ls.has_record(ports.conn, key) or any(m.get("state") != "landed" for m in members):
            continue
        maybe = [u.initiative for u, filed in unread if lr.maybe_in_epic(u, epic, filed)]
        if maybe:
            events.append(f"epic {epic}: waits: the landing record of {', '.join(maybe)} cannot be read, and may be one of its initiatives")
            continue
        meta = ports.meta(record_text(members[0], "initiative"))
        branch, parent = meta.get("epic_branch"), meta.get("epic_parent")
        if not meta.get("epic_stack") or not branch or not parent:
            continue
        repo = ports_repo(ports, members[0])
        title = str(meta.get("epic_title") or epic)
        body = "\n".join([title, "", *(f"- {record_text(m, 'initiative')}: {m.get('landed_pr') or ''}".rstrip() for m in members), ""])
        ok, url = ports.forge.open_pr(repo, title, body, head=str(branch), base=str(parent))
        if not ok:
            events.append(f"epic {epic}: pull request for {branch} was not opened: {url}")
            continue
        now = ports.now()
        ls.put_record(ports.conn, {"initiative": key, "repo": str(members[0].get("repo") or ""), "branch": branch,
                                   "parent": parent, "state": "pr_open", "land_at": "epic", "phases": {},
                                   "pr": {"url": url, "title": title, "head": branch, "base": parent},
                                   "created_at": now, "updated_at": now})
        events.append(f"epic {epic}: every initiative has landed; opened {url} from {branch} to {parent}")
    return events


def _filed_epic(ports: Ports, found: lr.Unreadable) -> str | None:
    """The epic the unreadable row's initiative file names, or None: no file, none named, or not read. Asked only when
    the row's own JSON cannot say (`lr.maybe_in_epic` reads None as "maybe in any epic")."""
    if found.epic is not None:
        return None
    try:
        epic = (ports.meta(found.initiative).get("initiative") or {}).get("epic")
    except Exception:  # an initiative whose files cannot be read: its epic is unknown
        return None
    return str(epic) if epic else None


def meta_with_issue(meta: LandMeta, issue: str | None) -> LandMeta:
    """Pure. `meta` with the initiative's own `issue` set, so the pull request's reference reads `Closes #n`. None leaves it as is."""
    if issue is None:
        return meta
    return {**meta, "initiative": {**(meta.get("initiative") or {}), "issue": issue}}


# The lander opens two kinds of pull request and no other: an initiative's (`lander_pr.push_and_open`, reached from
# `_open_pr`) and an epic stack's (`ports.forge.open_pr` in the epic roll-up, whose body lists member initiatives and
# carries no item). A phase is merged into `init/<initiative>` locally and has no pull request, so this is the one link.
def _synced_meta(ports: Ports, initiative: str, meta: LandMeta) -> LandMeta:
    """`meta` carrying the issue the sync port finds, asked only when the initiative has none. A failed sync is logged and never blocks the pull request."""
    if (meta.get("initiative") or {}).get("issue"):
        return meta
    try:
        found = ports.sync_issue(initiative)
    except Exception as exc:
        ports.log(f"lander: {initiative}: its issue was not synced: {type(exc).__name__}: {exc}")
        return meta
    return meta_with_issue(meta, found)


def _open_pr(ports: Ports, record: lr.LandingRecord, tasks: Sequence[Row], meta: LandMeta, repo: Path,
             branch: str, parent: str, note: str = "", approved: str = "") -> tuple[lr.LandingRecord, list[str]] | Outcome:
    """Refresh onto the parent, run the gate checks, push, and open the one pull request (or find the one already open).
    `note` is a line the body carries (the new model's gate it passed, `lander_review.pr_note`). On the new model
    `approved` is the tip that gate passed at, and the only one the pull request opens at (`lander_pr.open_at`)."""
    initiative = record_text(record, "initiative")
    ident = ls.item_id(ls.INITIATIVE_LAND, initiative)
    refreshed = ops.take_parent_forward(ports.conn, repo, initiative=initiative, parent_ref=parent_ref_of(repo, parent),
                                        worker=ports.worker, now=ports.now(), fetch=lambda b: ports.fetch(repo, b))
    if refreshed.status == "conflict":
        return Outcome("failed", ident, f"merging {parent} into {branch} conflicted in {', '.join(refreshed.paths)}",
                       tuple(_send_back_initiative(ports, record, "conflict", refreshed.detail, refreshed.paths)))
    if not refreshed.ok:
        return Outcome("failed", ident, refreshed.detail)
    meta = _synced_meta(ports, initiative, meta)
    if approved:
        held = store_lease.acquire(ports.conn, ops.branch_lease(initiative), ports.worker, ports.now(), LAND_CLAIM_SECONDS)
        if not held.ok:
            return Outcome("waiting", ident, f"{held.holder or 'another worker'} is moving the branch of {initiative}")
        try:
            return lander_pr.open_at(ports, record, tasks, meta, repo, (branch, parent), note, approved)
        finally:
            store_lease.release(ports.conn, ops.branch_lease(initiative), ports.worker, int(held.epoch or 0))
    passed, output = lg.on_scratch(repo, branch, lambda tree: ports.checks(repo, tree, "ticket"))
    if not passed:
        return Outcome("failed", ident, f"gate checks failed on {branch}",
                       tuple(_send_back_initiative(ports, record, "checks", output)))
    return lander_pr.push_and_open(ports, record, tasks, meta, repo, (branch, parent), note)


def _send_back_initiative(ports: Ports, record: lr.LandingRecord, cause: str, detail: str, paths: Sequence[str] = ()) -> list[str]:
    """An initiative that conflicts with its parent, or fails its gate, goes back to build in a final `integrate` phase.

    The `integrate` branch is cut from the initiative tip, so it holds every merged phase; for a conflict the
    conflicted merge of the parent is committed on it first. Nothing already merged is rebuilt."""
    initiative, branch, parent = record_text(record, "initiative"), record_text(record, "branch"), record_text(record, "parent")
    repo, phase = ports_repo(ports, record), lr.INTEGRATE_PHASE
    integrate = ops.phase_branch(initiative, phase)
    integrate_tip, _, why = lg.ensure_branch(repo, integrate, branch)
    if integrate_tip is None:
        ports.notify("needs_chair", {"initiative": initiative, "reason": why})
        return [f"{initiative}: could not cut {integrate}: {why}"]
    lg.merge_into(repo, branch=integrate, source=branch, message=f"{initiative}: bring {integrate} up to {branch}")
    if cause == "conflict":
        marked = lg.conflict_commit(repo, branch=integrate, source=parent_ref_of(repo, parent),
                                    message=f"{initiative}: merge {parent} into {integrate} (conflicted, to rectify)")
        if marked.status == "error":
            ports.notify("needs_chair", {"initiative": initiative, "reason": marked.detail})
            return [f"{initiative}: could not prepare the integrate base: {marked.detail}"]
        title, body = f"Integrate with {parent}: resolve the conflicts", ops.rectify_body(parent, phase, paths or marked.paths, "")
    else:
        title, body = f"Integrate with {parent}: the gate checks fail", ops.rectify_body(parent, phase, (), detail)
    task = ports.file_rectify(initiative, phase, title, body)
    if task is None:
        ports.notify("needs_chair", {"initiative": initiative, "reason": detail})
        return [f"{initiative} cannot land and no integrate task could be filed: {detail}"]
    current = ls.get_record(ports.conn, initiative) or record.copy()
    stored = str(current.get("state") or "building")
    moved = lr.initiative_move_allowed(stored, "conflicted")
    branch_tip = _branch_tip(repo, branch) if cause == "conflict" else None
    if moved or branch_tip:
        # `conflict_tip` is the branch tip the conflict was met at; the requeue rule reads it once the record is no
        # longer `conflicted` (`conflict_requeue`).
        sent = lr.with_state(current, "conflicted", ports.now(), error=detail, conflict_cause=cause) if moved else current
        ls.put_record(ports.conn, {**sent, **({"conflict_tip": branch_tip} if branch_tip else {})})
    return [f"{initiative} sent back to build: integrate task {task}"]


def merge_caused(cause: object) -> bool:
    """Pure. Whether a `conflicted` record's cause (`conflict_cause`) is its parent's merge, the only cause a fresh
    merge can clear. One sent back for its gate checks merges cleanly all along: it stays until its integrate task
    settles. A record stored before the cause was recorded has none, and is taken as merge-caused: the stale merge
    conflicts of 2026-12-06 are the records this re-check exists for."""
    return cause in (None, "", "conflict")


def recheck_decision(paths: Sequence[str] | None) -> Literal["clear", "keep"]:
    """Pure. Whether a conflicted record is cleared. `paths` is empty when the merge was clean, the conflicting paths
    when it was not, None when it could not be tried."""
    return "clear" if paths is not None and len(paths) == 0 else "keep"


def _probe_merge(repo: Path, tip: str, parent_ref: str) -> tuple[str, ...] | None:
    """Edge. Merge `parent_ref` into `tip` on a throwaway worktree and move no ref. () when it is clean, else the
    unmerged paths. A worktree that could not be made gives its error text in place of paths. A failure that names no
    path and prints nothing gives None: the merge could not be tried, and `recheck_decision` keeps the record."""
    def attempt(tree: Path) -> tuple[bool, str]:
        merged, out = lg.git(tree, *lg.IDENTITY, *lg.NO_RERERE, "merge", "--no-commit", "--no-ff", parent_ref)
        return (True, "") if merged else (False, lg.git(tree, "diff", "--name-only", "--diff-filter=U")[1] or out)
    clean, out = lg.on_scratch(repo, tip, attempt)
    return () if clean else (tuple(p for p in out.splitlines() if p) or None)


def recheck_conflicted(ports: Ports, initiative: str) -> list[str]:
    """Edge. A record sent back as `conflicted` by a merge of its parent is tried against the parent afresh each pass,
    on the initiative tip origin holds (`_fetched_tip`; a local branch diverged from origin's waits a pass).
    Once the parent merges cleanly into the initiative tip the record leaves `conflicted`. While it still conflicts
    nothing is filed: the integrate task from the first conflict stands. One sent back for its gate checks is not
    tried at all (`merge_caused`)."""
    record = ls.get_record(ports.conn, initiative)
    if record is None or not live(record) or record.get("state") != "conflicted":
        return []
    if not merge_caused(record.get("conflict_cause")):
        return []
    try:
        repo = ports_repo(ports, record)
    except LookupError:
        return []
    branch, parent = record_text(record, "branch"), record_text(record, "parent")
    # Fetched first: the resolution may have been pushed from another machine, and this clone's branch is then stale.
    tip = _fetched_tip(ports, repo, branch)
    if tip is None:
        return []
    if recheck_decision(_probe_merge(repo, tip, parent_ref_of(repo, parent))) == "keep":
        return []
    current = ls.get_record(ports.conn, initiative) or record
    if current.get("state") != "conflicted" or not lr.initiative_move_allowed("conflicted", "building"):
        return []
    ls.put_record(ports.conn, lr.with_state(current, "building", ports.now(), error=""))
    return [f"{initiative}: {parent} now merges cleanly into {branch}; the conflict is cleared", *_close_integrate(ports, initiative)]


def _close_integrate(ports: Ports, initiative: str) -> list[str]:
    """Edge. A cleared conflict leaves the integrate task and its queue row with nothing to resolve: drop the task nobody
    began and finish the row nobody holds, so no build runs on the stale conflict markers of the integrate branch."""
    from harness import store_phases, store_queue

    phase = lr.INTEGRATE_PHASE
    stored = {str(r["task_id"]) for r in store_queue.read(ports.conn, initiative, "task")}
    ids = [i for i in ops.unstarted_rectify_ids(ports.tasks(initiative), phase) if i in stored]
    for ident in ids:
        store_queue.upsert(ports.conn, {"kind": "task", "initiative": initiative, "task_id": ident, "state": "dropped",
                                        "updated_at": ports.now(), "updated_by": ports.worker})
    rows = store_phases.finish_unheld_phase(ports.conn, initiative, phase, ports.worker, "the conflict with the parent cleared")
    dropped = [f"{initiative}: dropped integrate task {ident}" for ident in ids]
    return [*dropped, *([f"{initiative}: finished the {phase} row"] if rows else [])]


def _finish_landed(ports: Ports, record: lr.LandingRecord, tasks: Sequence[Row], url: str | None) -> list[str]:
    """The bookkeeping after the pull request merged: every task done, the record landed, the branches cleaned.

    Each part reads what is already so: a task already done is skipped, a landed record is left, a missing branch is
    not an error. So a land that died anywhere after the merge finishes cleanly when it runs again."""
    initiative = record_text(record, "initiative")
    pr = url or str((record.get("pr") or {}).get("url") or "")
    events: list[str] = []
    refused: list[str] = []
    for task in tasks:
        if task.get("state") == "approved":
            why = ports.mark_done(initiative, str(task["id"]), pr)
            if why is not None:
                refused.append(f"{task['id']}: {why}")
    if refused:
        events.append(f"{initiative}: not marked done: {'; '.join(refused)}")
    current: lr.LandingRecord = ls.get_record(ports.conn, initiative) or record.copy()
    if current.get("state") != "landed":
        stored = str(current.get("state") or "building")
        if not lr.initiative_move_allowed(stored, "landed"):
            current = {**current, "state": "assembled"}
        ls.put_record(ports.conn, lr.with_state(current, "landed", ports.now(), landed_pr=pr))
        events.append(f"{initiative} recorded landed")
    if not refused:
        events += _clean(ports, current)
    return events


def _clean(ports: Ports, record: lr.LandingRecord) -> list[str]:
    """Delete the landed initiative's branches, here and on origin. Only ever called after the forge says it merged."""
    initiative, repo = record_text(record, "initiative"), ports_repo(ports, record)
    ok, listed = lg.git(repo, "for-each-ref", "--format=%(refname:short)", f"refs/heads/epic/{initiative}/")
    phases = [b for b in listed.splitlines() if b] if ok else []
    landed_tip = lg.rev(repo, f"refs/heads/{record_text(record, 'branch')}")
    # The guard before any delete: a phase branch goes only when the branch that landed holds its tip. One that holds
    # more (a blocked phase's approved work, a build that finished after the land) is kept and named.
    kept = [b for b in phases if landed_tip is None or not lg.is_ancestor(repo, b, landed_tip)]
    doomed = [b for b in phases if b not in kept]
    if landed_tip is not None:
        doomed.append(record_text(record, "branch"))
    gone: list[str] = []
    for branch in doomed:
        deleted, _ = lg.git(repo, "branch", "-D", branch)
        if deleted:
            gone.append(branch)
        ports.forge.delete_branch(repo, branch)
    events = [f"{initiative}: deleted {len(gone)} branch(es)"] if gone else []
    if kept:
        events.append(f"{initiative}: kept {', '.join(kept)}: not in what landed")
    return events


# -- blocked phases -----------------------------------------------------------------------------------------------

def settle_blocked(ports: Ports, record: lr.LandingRecord, tasks: Sequence[Row]) -> list[str]:
    """Apply `on_blocked` to an initiative with a phase whose task is quarantined past repair.

    `hold`: the initiative waits, and the operator is told once, with the choices. `split`: the blocked phase and
    every phase that depends on it move to a follow-up initiative, and this one lands without them; it is refused,
    and held instead, when a merged phase depends on the blocked one."""
    initiative = record_text(record, "initiative")
    meta = ports.meta(initiative)
    states = lr.phase_states(record, tasks)
    blocked = [p for p in states if any(t.get("state") == "quarantined" for t in lr.phase_tasks(tasks, p))
               and states[p] not in ("merged",)]
    if not blocked:
        return []
    policy = resolve_on_blocked(meta.get("cartridge") or {}, (meta.get("initiative") or {}).get("on_blocked"))
    parents = lr.phase_parents(tasks)
    events: list[str] = []
    current = record.copy()
    for phase in blocked:
        entry = (current.get("phases") or {}).get(phase) or {}
        if policy == "split":
            moving, why = lr.blocked_split(parents, states, phase)
            follow = ports.split_blocked(initiative, moving) if moving else None
            if follow is not None:
                events.append(f"{initiative}: blocked phase {phase} and its dependents ({', '.join(moving)}) moved to {follow}")
                continue
            why = why or "the split could not be made"
        else:
            why = "on_blocked is hold"
        if entry.get("state") != "blocked" or not entry.get("told"):
            stored = str(entry.get("state") or "open")
            fields = lr.PhaseEntry(told=True, error=why)
            if lr.phase_move_allowed(stored, "blocked"):
                fields["state"] = "blocked"
            current = lr.with_phase(current, phase, ports.now(), **fields)
            ls.put_record(ports.conn, current)
            ports.notify("blocked", {"initiative": initiative, "phase": phase, "reason": why,
                                     "choices": ["split the phase into a follow-up initiative", "drop the phase", "fix the task"]})
            events.append(f"{initiative}: phase {phase} is blocked ({why}); the operator has been told")
    return events


# -- the sweep and the loop ---------------------------------------------------------------------------------------

def sweep(ports: Ports, initiatives: Collection[str] | None = None) -> list[str]:
    """Queue what an event missed. It never does the work itself.

    Every built phase of a live record gets a `phase_merge` item, every assembled initiative an `initiative_land`,
    and an initiative with a blocked phase has its `on_blocked` policy applied. With `initiatives`, only those: a lane
    sweeps its own, so a record is only ever read and written by the lane that owns it."""
    events: list[str] = []
    for record in ls.list_records(ports.conn).records:
        if not live(record) or (initiatives is not None and record_text(record, "initiative") not in initiatives):
            continue
        initiative = record_text(record, "initiative")
        tasks = ports.tasks(initiative)
        if not tasks:
            continue
        events += _lift_merge_hold(ports, record)
        events += settle_blocked(ports, record, tasks)
        current = ls.get_record(ports.conn, initiative) or record
        for phase in lr.mergeable_phases(current, tasks):
            if ops.queue_phase(ports.conn, ls.get_record(ports.conn, initiative) or current, phase, now=ports.now(), reason="sweep"):
                events.append(f"sweep: queued phase {phase} of {initiative}")
        if lr.initiative_state(current, tasks) in ("assembled", "pr_open") and ls.enqueue(
            ports.conn, ls.INITIATIVE_LAND, initiative, repo=str(current.get("repo") or ""),
            parent=str(current.get("parent") or ""), now=ports.now(), reason="sweep",
        ):
            events.append(f"sweep: queued {initiative} to land")
    return events


def requeue_conflict_land(ports: Ports, initiative: str, cleared: bool = False) -> list[str]:
    """Edge. Queue a failed conflict land again, from nothing (`retry`), once `recheck_conflicted` cleared its record
    (`cleared`) or its branch moved since the conflict, read after a fetch so a push from another machine counts;
    see `conflict_requeue`."""
    record = ls.get_record(ports.conn, initiative)
    item = ls.get_item(ports.conn, ls.item_id(ls.INITIATIVE_LAND, initiative))
    if record is None or item is None or not ended_in_conflict(item):
        return []
    branch, parent = record_text(record, "branch"), record_text(record, "parent")
    try:
        repo = ports_repo(ports, record)
    except LookupError:
        return []
    tip = _fetched_tip(ports, repo, branch)
    holds_parent = bool(tip) and not record.get("conflict_tip") and lg.is_ancestor(repo, parent_ref_of(repo, parent), str(tip))
    if not conflict_requeue(record, tip, holds_parent, cleared):
        return []
    queued = ls.enqueue(ports.conn, ls.INITIATIVE_LAND, initiative, repo=str(record.get("repo") or ""), parent=parent,
                        now=ports.now(), reason="sweep", retry=True)
    why = f"{parent} no longer conflicts with {branch}" if cleared else f"{branch} moved since its conflict"
    return [f"sweep: requeued {initiative} to land: {why}"] if queued else []


def _lift_merge_hold(ports: Ports, record: lr.LandingRecord) -> list[str]:
    """Edge. Lift a merge hold so the merge is tried again: once origin's branch of its phase has moved
    (`lander_hold.hold_lifted`, a fresh count), or once an operator released it or its automatic retry is due
    (`lander_hold.retry_due`, the count kept on `retried`). A drift kept beside it stays as a hold of its own. Any
    other record is left as it is, and read nothing for."""
    if not lander_hold.merge_held(record):
        return []
    hold = _held(record) or {}
    initiative, phase = record_text(record, "initiative"), str(hold.get("phase") or "")
    try:
        repo = ports_repo(ports, record)
    except LookupError:
        return []
    now = ports.now()
    tip = _origin_phase_tips(repo, initiative, [phase]).get(phase) if phase else None
    moved = lander_hold.hold_lifted(record, tip)
    if not moved and not lander_hold.retry_due(hold, now):
        return []
    current = ls.get_record(ports.conn, initiative) or record
    left = lander_hold.without_merge_hold(_held(current), now)
    ls.put_record(ports.conn, {**current, "held": left, "retried": None if moved else _held(current), "updated_at": now})
    branch = ops.phase_branch(initiative, phase)
    if moved:
        why = f"{branch} moved on origin to {str(tip)[:12]}"
    elif hold.get("released") is True:
        why = "an operator released it"
    else:
        why = f"its retry is due ({hold.get('cause')}, attempt {hold.get('attempts')})"
    kept = f"; {initiative} stays held: {left.get('reason')}" if left else ""
    what = f"phase {phase} is tried again" if phase else "its pull-request gate is decided again"  # a review hold
    return [f"sweep: {initiative}: {why}; the merge hold is lifted and {what}{kept}"]


def _forget_retry(ports: Ports, initiative: str) -> None:
    """Edge. A phase merged: the count a lifted merge hold left for its retry is no longer anyone's."""
    current = ls.get_record(ports.conn, initiative)
    if current is not None and current.get("retried"):
        ls.put_record(ports.conn, {**current, "retried": None, "updated_at": ports.now()})


def stale_items[R: Row](items: Sequence[R], now: str, limit: int = QUEUE_ALARM_SECONDS) -> list[R]:
    """Pure. The open queue items older than `limit` seconds, oldest first: approved work that is waiting and not moving.

    A land whose pull request waits for a person is not stalled, however long the person takes."""
    return sorted(
        (
            i for i in items
            if i["state"] in ("queued", "claimed", "failed") and i.get("queued_at")
            and ops.later(str(i["queued_at"]), limit) <= now
            and not str(i.get("last_error") or "").startswith(PERSON_GATE_NOTE)
        ),
        key=lambda i: (str(i["queued_at"]), str(i["id"])),
    )


def alarm_kind(item: Row) -> str:
    """Pure. How a stale item is told. One that has failed (it ran, and its error came back) needs a person:
    `needs_chair`, with its last error as the reason. One queued or claimed is `stalled`: it is waiting (on a person's
    review, on checks, on a lander that is down), and an error it once had is not news. The alarm reads the queue
    before the sweep queues failed items again, so a failure is still `failed` when it is read."""
    return "needs_chair" if item["state"] == "failed" else "stalled"


def queue_alarm(ports: Ports, limit: int = QUEUE_ALARM_SECONDS, initiatives: Collection[str] | None = None) -> list[str]:
    """Tell the chair, once per queueing, about each item that has waited past `limit`: what it is, since when, and
    the last error. This is the stall alarm's view of landing: a lander that dies, or an item nothing can finish,
    shows up here instead of as silence. With `initiatives`, only their items (a lane's own)."""
    events: list[str] = []
    items = [i for i in ls.list_items(ports.conn) if initiatives is None or str(i["initiative"]) in initiatives]
    for item in stale_items(items, ports.now(), limit):
        initiative, ident = str(item["initiative"]), str(item["id"])
        record = ls.get_record(ports.conn, initiative)
        alarms = (record or {}).get("queue_alarms")
        told: dict[str, object] = dict(alarms) if is_mapping(alarms) else {}
        if record is None or told.get(ident) == item["queued_at"] or _held(record):
            continue  # a held initiative's chair has been told already, with the reason
        reason = f"{ident} has waited since {item['queued_at']} ({item['state']}, {item.get('attempts') or 0} attempt(s))"
        if item.get("last_error"):
            reason += f": {item['last_error']}"
        ports.notify(alarm_kind(item), {"initiative": initiative, "phase": str(item.get("phase") or ""), "reason": reason})
        ls.put_record(ports.conn, {**record, "queue_alarms": {**told, ident: item["queued_at"]}})
        events.append(f"alarm: {reason}")
    return events


# -- batches ------------------------------------------------------------------------------------------------------

def changed_paths(repo: Path, branch: str, parent_ref: str) -> frozenset[str] | None:
    """The files the initiative branch changes against its parent (from their merge base); None when git cannot say."""
    ok, out = lg.git(repo, "diff", "--name-only", f"{parent_ref}...{branch}")
    return frozenset(p for p in out.splitlines() if p) if ok else None


def _disjoint(mine: frozenset[str], batch: Sequence[Row], paths: Mapping[str, frozenset[str] | None]) -> bool:
    """Pure. Whether `mine` shares no file with any member of `batch`; a member whose files are not known shares all."""
    for member in batch:
        theirs = paths.get(str(member["id"]))
        if theirs is None or mine & theirs:
            return False
    return True


def disjoint_batches(items: Sequence[Row], paths: Mapping[str, frozenset[str] | None], size: int) -> list[list[Row]]:
    """Pure. The queue's lands grouped for landing together, in queue order.

    Members of a batch share a repo and a parent and change no file in common. An item goes into the first batch of
    its repo and parent that it does not overlap and that has room; else it starts one. An item whose files are not
    known overlaps everything. With `size` 1 every batch is one item, which is landing one at a time."""
    batches: list[list[Row]] = []
    for item in items:
        mine = paths.get(str(item["id"]))
        home = next(
            (b for b in batches
             if len(b) < size and mine is not None and (b[0]["repo"], b[0]["parent"]) == (item["repo"], item["parent"])
             and _disjoint(mine, b, paths)),
            None,
        )
        if home is None:
            batches.append([item])
        else:
            home.append(item)
    return batches


def _check_together(ports: Ports, repo: Path, parent_ref: str, branches: Sequence[str]) -> tuple[bool, str]:
    """Merge every member onto the parent in a scratch tree and run the gate checks there, once, for the batch."""
    def check(tree: Path) -> tuple[bool, str]:
        for branch in branches:
            # rerere off, as on every merge the lander makes: a recorded resolution must not make a batch look clean.
            ok, out = lg.git(tree, *lg.IDENTITY, *lg.NO_RERERE, "merge", "--no-ff", "--no-edit", "-m", f"batch: {branch}", branch)
            if not ok:
                lg.git(tree, "merge", "--abort")
                return False, f"{branch} does not merge with the rest of the batch: {out.splitlines()[0] if out else 'conflict'}"
        return ports.checks(repo, tree, "ticket")

    return lg.on_scratch(repo, parent_ref, check)


def land_batch(ports: Ports, items: Sequence[Row]) -> list[Outcome]:
    """Land several initiatives that change no file in common, each through its own pull request.

    Each is refreshed onto the same parent and its pull request opened, so their checks run side by side. The members
    are then merged together on the parent in a scratch tree and the gate checks run there once. When that passes,
    each pull request is merged in queue order without refreshing again. A member that is not ready (a person merges
    it, its checks are red, it conflicts) drops out and is handled as a single land; when the members do not pass
    together, only the first is landed and the rest wait for the next pass."""
    if len(items) < 2:
        return [land_initiative(ports, str(i["initiative"])) for i in items]
    prepared: list[Row] = []
    outcomes: list[Outcome] = []
    for item in items:
        outcome = land_initiative(ports, str(item["initiative"]), merge=False)
        if outcome.status == "waiting" and outcome.detail.startswith(PREPARED_NOTE):
            prepared.append(item)
        else:
            outcomes.append(outcome)  # landed already, waiting on a person or a stack, sent back, or failed
    if len(prepared) < 2:
        return [*outcomes, *(land_initiative(ports, str(i["initiative"])) for i in prepared)]
    records = [ls.get_record(ports.conn, str(i["initiative"])) or {} for i in prepared]
    repo, parent = ports_repo(ports, records[0]), str(records[0].get("parent") or "")
    passed, why = _check_together(ports, repo, parent_ref_of(repo, parent), [record_text(r, "branch") for r in records])
    if not passed:
        first = land_initiative(ports, str(prepared[0]["initiative"]))
        note = f"batch of {len(prepared)} on {parent} does not pass together ({why.splitlines()[0] if why else 'checks failed'}); landing one at a time"
        return [*outcomes, Outcome(first.status, first.item, first.detail, (note, *first.events))]
    names = ", ".join(str(i["initiative"]) for i in prepared)
    for n, item in enumerate(prepared):
        outcome = land_initiative(ports, str(item["initiative"]), refresh_when_behind=False)
        lead = (f"batch on {parent}: {names} change no file in common and pass together",) if n == 0 else ()
        outcomes.append(Outcome(outcome.status, outcome.item, outcome.detail, (*lead, *outcome.events)))
    return outcomes


def _land_paths(ports: Ports, items: Sequence[Row]) -> dict[str, frozenset[str] | None]:
    """Each queued land's changed files, for grouping; None for one whose record or repository cannot be read."""
    found: dict[str, frozenset[str] | None] = {}
    for item in items:
        record = ls.get_record(ports.conn, str(item["initiative"]))
        try:
            repo = ports_repo(ports, record) if record else None
        except LookupError:
            repo = None
        found[str(item["id"])] = (
            changed_paths(repo, record_text(record, "branch"), parent_ref_of(repo, str(record.get("parent") or "")))
            if record and repo is not None else None
        )
    return found


def perform(ports: Ports, item: Row) -> Outcome:
    if item["kind"] == ls.PHASE_MERGE:
        return merge_phase(ports, str(item["initiative"]), str(item["phase"]))
    return land_initiative(ports, str(item["initiative"]))


# -- reconciliation -----------------------------------------------------------------------------------------------

def _origin_drift(repo: Path, record: lr.LandingRecord, origin_ref: str) -> list[Drift]:
    """The record's merged phases against origin's copy of the initiative branch, as last fetched."""
    shas = [sha for _, tip, merge in merged_entries(record) for sha in (tip, merge) if sha]
    on_branch = {sha: lg.is_ancestor(repo, sha, origin_ref) for sha in shas}
    known = {sha: on_branch[sha] or lg.rev(repo, sha) is not None for sha in shas}
    return phase_drift(record, on_branch, known)


@dataclass(frozen=True)
class Judgement:
    """What one reconciliation found. `reason` holds the initiative (None: the record and origin agree). `judged`
    False means the judgement waits for another pass, and an existing hold stands as it is."""

    events: tuple[str, ...] = ()
    reason: str | None = None
    judged: bool = True


def _repair(ports: Ports, repo: Path, record: lr.LandingRecord, repairs: Sequence[Drift], origin_ref: str) -> Judgement:
    """Under the branch lease: merge each repairable phase into origin's branch as it stands, push it (a plain push,
    which origin refuses unless it is a fast-forward), and only then rewrite the record. A merge that fails holds,
    with why; a push origin refuses puts the local branch back and waits for the next pass."""
    initiative, branch = record_text(record, "initiative"), record_text(record, "branch")
    start, local = lg.rev(repo, origin_ref), lg.rev(repo, f"refs/heads/{branch}")
    if start is None:
        return Judgement((f"reconcile: {initiative} waits: {origin_ref} is not a commit",), judged=False)
    if local is None:
        moved, why = lg.git(repo, "branch", "--no-track", branch, start)
    elif local != start and lg.is_ancestor(repo, local, start):
        moved, why = lg.git(repo, "update-ref", f"refs/heads/{branch}", start, local)
    elif local != start and lg.is_ancestor(repo, start, local):
        # This clone is ahead: a repair (or a merge) made here and never pushed, say by a lander that died between
        # its merge and its push. Build on it, and the push below publishes it as a fast-forward.
        start, moved, why = local, True, ""
    elif local != start:
        # Diverged. The same tree is a second merge commit of what origin holds: reset to origin's and repair there.
        lg.git(repo, "update-ref", fetched_ref(branch), start)
        settled = settle_diverged(repo, branch, lr.recorded_shas(record))
        if settled.kind == Kind.DIVERGED_CONTENT:
            return Judgement(reason=settled.detail)
        if settled.kind != Kind.RESET:
            return Judgement((f"reconcile: {initiative} waits: {settled.detail}",), judged=False)
        moved, why = True, ""
    else:
        moved, why = True, ""
    if not moved:
        return Judgement((f"reconcile: {initiative} waits: {branch} could not be brought to origin's tip: {why}",), judged=False)
    kept = kept_shas(record, [d.phase for d in repairs])
    for drift in repairs:
        merged = lg.merge_into(repo, branch=branch, source=drift.tip, recorded=kept,
                               message=f"{initiative}: merge phase {drift.phase} again (the record said merged; {branch} did not hold it)")
        if not merged.ok:
            lg.git(repo, "update-ref", f"refs/heads/{branch}", start)
            return Judgement(reason=f"{drift.reason}, but that merge failed: {merged.detail}")
    tip = lg.rev(repo, f"refs/heads/{branch}") or start
    pushed, why = lg.git(repo, "push", "--quiet", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
    if not pushed:
        lg.git(repo, "update-ref", f"refs/heads/{branch}", start, tip)
        return Judgement((f"reconcile: {initiative} waits: origin refused the repaired {branch}: {why.splitlines()[0] if why else 'push failed'}",),
                         judged=False)
    lg.git(repo, "update-ref", origin_ref, tip)
    current = ls.get_record(ports.conn, initiative) or record.copy()
    for drift in repairs:
        current = lr.with_phase(current, drift.phase, ports.now(), tip=drift.tip, merge_sha=tip, repaired_at=ports.now())
    ls.put_record(ports.conn, current)
    return Judgement(tuple(f"reconcile: {initiative}: {d.reason}; {branch} is pushed at {tip[:12]}" for d in repairs))


def _origin_phase_tips(repo: Path, initiative: str, phases: Sequence[str]) -> dict[str, str]:
    """Edge. The tip of each phase's branch on origin, in one read; a phase whose branch origin lacks is absent. Each
    tip this clone does not have yet is fetched into origin's remote-tracking ref, so it can be judged and merged."""
    names = {f"refs/heads/{ops.phase_branch(initiative, p)}": p for p in phases}
    if not names:
        return {}
    ok, out = lg.git(repo, "ls-remote", "origin", *names)
    if not ok:
        return {}
    tips = {names[ref]: sha for sha, _, ref in (line.partition("\t") for line in out.splitlines()) if ref in names}
    for phase, sha in tips.items():
        if lg.rev(repo, sha) is None:
            name = ops.phase_branch(initiative, phase)
            lg.git(repo, "fetch", "--quiet", "origin", f"+refs/heads/{name}:refs/remotes/origin/{name}")
    return {phase: sha for phase, sha in tips.items() if lg.rev(repo, sha)}


def _moved(ports: Ports, repo: Path, record: lr.LandingRecord, origin_ref: str) -> list[Drift]:
    """Edge. `moved_phases` for this record, against origin's copy of the initiative branch as last fetched."""
    initiative = record_text(record, "initiative")
    tips = _origin_phase_tips(repo, initiative, [phase for phase, _, _ in merged_entries(record)])
    if not tips:
        return []
    tasks = ports.tasks(initiative)
    settled = {phase: all(str(t.get("state")) in ("approved", "done", "dropped") for t in lr.phase_tasks(tasks, phase))
               for phase in tips}
    return moved_phases(record, tips, {sha: lg.is_ancestor(repo, sha, origin_ref) for sha in tips.values()}, settled)


def _moved_unleased(ports: Ports, repo: Path, record: lr.LandingRecord) -> bool:
    """Edge. Whether a phase of an unpublished record has moved on origin, read without the branch lease (it fetches
    only into remote-tracking refs). An origin that lacks the branch, or cannot be read, has nothing moved to merge."""
    origin_ref, _ = fetch_origin(repo, record_text(record, "branch"))
    return origin_ref is not None and bool(_moved(ports, repo, record, origin_ref))


def _judge(ports: Ports, repo: Path, initiative: str) -> Judgement:
    """Under the branch lease: the record, read again, against origin's branch, fetched now.

    A published initiative is judged whole: every merged phase on origin's branch. Before that, only a phase whose
    branch moved on origin after its merge is judged, and only once origin's branch holds the record: a branch the
    building host kept local is `adopt_branch`'s to settle."""
    record = ls.get_record(ports.conn, initiative)
    if record is None:
        return Judgement(judged=False)
    branch = record_text(record, "branch")
    origin_ref, unreadable = fetch_origin(repo, branch)
    if origin_ref is None:
        # Not on origin: not pushed yet, so not the lander's to judge. Unreadable: try again next pass.
        return Judgement((f"reconcile: {initiative} waits: origin could not be read: {unreadable}",) if unreadable else (), judged=False)
    drifts = _origin_drift(repo, record, origin_ref)
    if not published(record):
        if drifts:
            return Judgement(judged=False)
        moved = _moved(ports, repo, record, origin_ref)
        if moved:
            return _repair(ports, repo, record, moved, origin_ref)
        hold = _held(record)  # a hold this judgement set is lifted once nothing moved is left; adopt's is adopt's
        return Judgement(judged=bool(hold) and not str((hold or {}).get("reason") or "").startswith(ADOPT_HOLD))
    if drifts:
        for drift in drifts:  # a tip may still be on origin's copy of its phase branch
            phase = ops.phase_branch(initiative, drift.phase)
            lg.git(repo, "fetch", "--quiet", "origin", f"+refs/heads/{phase}:refs/remotes/origin/{phase}")
        drifts = _origin_drift(repo, record, origin_ref)
    drifts = with_moved(drifts, _moved(ports, repo, record, origin_ref))
    holds = [d.reason for d in drifts if d.action == "hold"]
    repairs = [d for d in drifts if d.action == "remerge"]
    if not repairs:
        return Judgement(reason="; ".join(holds) or None)
    repaired = _repair(ports, repo, record, repairs, origin_ref)
    if not repaired.judged:
        return repaired
    return Judgement(repaired.events, "; ".join([*holds, *([repaired.reason] if repaired.reason else [])]) or None)


def reconcile(ports: Ports, initiative: str) -> list[str]:
    """Check what the landing record says merged against origin's initiative branch, and act on what disagrees.

    A published initiative (assembled, or with a pull request open, and its branch on origin) is judged whole. Before
    that only a phase whose branch moved on origin after its merge is judged (`moved_phases`), and only once origin's
    branch holds the record: a branch the building host kept local is not a phase lost. The whole judgement runs
    under the initiative's branch lease, after a fetch, and is made again on what that fetch brought.

    A phase recorded merged whose tip this clone has, or can fetch from origin's phase branch, is merged into origin's
    branch again and pushed, as is a phase whose branch on origin moved to a tip the branch does not hold (a phase
    rebuilt after its merge); its tip and merge commit are rewritten on the record only once the push is taken. A
    copy here that diverged from origin's with the same tree is reset to origin's first; with a different tree it
    holds, naming both commits. One that cannot
    be repaired holds the initiative, with the reason, and the chair is told once: nothing merges into it or lands
    from it until the record and origin agree again, which lifts the hold on the pass that sees it. A busy lease waits."""
    record = ls.get_record(ports.conn, initiative)
    if record is None or not live(record) or not merged_entries(record):
        return []
    try:
        repo = ports_repo(ports, record)
    except LookupError:
        return []
    if not published(record) and not _held(record) and not _moved_unleased(ports, repo, record):
        return []  # a branch still being built is not leased for a look that finds nothing: its builder may be merging
    lease = store_lease.acquire(ports.conn, ops.branch_lease(initiative), ports.worker, ports.now(), ops.CLAIM_SECONDS)
    if not lease.ok:
        return [f"reconcile: {initiative} waits: {lease.holder or 'another worker'} is moving {record_text(record, 'branch')}"]
    try:
        judged = _judge(ports, repo, initiative)
        events = list(judged.events)
        if not judged.judged:
            return events
        current = ls.get_record(ports.conn, initiative) or record
        kept = lander_hold.reconciled_hold(_held(current), judged.reason, ports.now())
        if kept is not None:  # a merge hold is the sweep's to lift: a drift is kept beside it, never in its place
            return events + _drift_beside(ports, current, kept, judged.reason)
        held, news = held_after(_held(current), judged.reason, ports.now())
        if news:
            ls.put_record(ports.conn, {**current, "held": held, "updated_at": ports.now()})
            if held is None:
                events.append(f"reconcile: {initiative}: the record and origin's {record_text(record, 'branch')} agree again; the hold is lifted")
            else:
                ports.notify("needs_chair", {"initiative": initiative, "reason": f"held: {held.get("reason", "")}"})
                events.append(f"reconcile: {initiative} is held: {held.get("reason", "")}")
        return events
    finally:
        store_lease.release(ports.conn, ops.branch_lease(initiative), ports.worker, int(lease.epoch or 0))


def _drift_beside(ports: Ports, record: lr.LandingRecord, kept: tuple[lr.Hold | None, bool], reason: str | None) -> list[str]:
    """Edge. Write a merge hold with reconciliation's drift kept beside it, or cleared from it; tell a new drift."""
    hold, news = kept
    if not news:
        return []
    initiative = record_text(record, "initiative")
    ls.put_record(ports.conn, {**record, "held": hold, "updated_at": ports.now()})
    if reason is None:
        return [f"reconcile: {initiative}: the record and origin's {record_text(record, 'branch')} agree again; the merge hold stays"]
    ports.notify("needs_chair", {"initiative": initiative, "reason": f"held: {reason}"})
    return [f"reconcile: {initiative} is held: {reason} (beside its merge hold)"]


# -- the pass -----------------------------------------------------------------------------------------------------

def tell_unreadable_rows(ports: Ports, unreadable: Sequence[lr.Unreadable]) -> list[str]:
    """Tell the chair once per stall of each landing-record row that does not read (`unreadable_notices`), and forget
    the ones that read again. The memory is `lander_notices`, never the row: the row is the evidence, left as it is."""
    tell, cleared = unreadable_notices(ls.told(ports.conn, UNREADABLE_KEY), unreadable)
    events: list[str] = []
    for found in tell:
        reason = unreadable_reason(found)
        ports.notify("needs_chair", {"initiative": found.initiative, "reason": reason})
        ls.remember(ports.conn, f"{UNREADABLE_KEY}{found.initiative}", reason_key(reason), ports.now())
        events.append(f"unreadable: {reason}")
    for key in cleared:
        ls.forget(ports.conn, key)
        events.append(f"unreadable: the landing record of {key.removeprefix(UNREADABLE_KEY)} reads again")
    return events


def plan_pass(ports: Ports) -> list[Lane]:
    """The shared start of a pass: the epics' pull requests, the records of phase-model initiatives the chair has
    queued and that have none (`lander_adopt.record_phase_initiatives`, before any lane runs, so each is made once),
    then the pass's work split into one lane per repository. Everything else per initiative (the sweep, the alarm,
    reconciliation, the items) happens in the lane that owns it, so a record has one writer in a pass while lanes run
    side by side; a record made here is swept, and its built phases merged, by its lane in this same pass.

    A landing-record row that does not read stops only its own initiative: its items are left out of the pass, the
    chair is told once, and every other initiative's pass goes on."""
    from agent_tools import lander_adopt  # adopt is built on this module, so it is imported here, at the call

    for line in [*land_epics(ports), *lander_adopt.record_phase_initiatives(ports)]:
        ports.log(line)
    table = ls.list_records(ports.conn)
    for line in tell_unreadable_rows(ports, table.unreadable):
        ports.log(line)
    records = [r for r in table.records if live(r)]
    where: dict[str, str] = {}
    for record in records:
        try:
            where[record_text(record, "initiative")] = str(ports_repo(ports, record))
        except LookupError:
            continue
    queued = without_unreadable(ls.claimable(ls.list_items(ports.conn), ports.now()), table.unreadable)
    return lanes(records, without_retired(queued, table.records), where)


DEAD_PHASE_REASON = "every task of the phase is dropped"


def dead_phase(item: Row, tasks: Sequence[Row]) -> bool:
    """Pure. Whether `item` is a phase merge whose phase has tasks and every one of them dropped: nothing is left to merge.

    A row stranded before a removal finished its queue, or queued by a race with one, reads so. A phase with no tasks
    is not dead here: it is merged, or refused, as before."""
    if item.get("kind") != ls.PHASE_MERGE:
        return False
    mine = lr.phase_tasks(tasks, str(item.get("phase") or ""))
    return bool(mine) and all(t.get("state") == "dropped" for t in mine)


def _finish_dead(ports: Ports, item: Row) -> None:
    """Edge. Finish a dead phase's merge item as removed, unclaimed and unperformed, and say so in one line."""
    if ls.finish_removed(ports.conn, str(item["id"]), now=ports.now(), reason=DEAD_PHASE_REASON):
        ports.log(f"{item['id']}: removed: {item['initiative']} phase {item['phase']}: {DEAD_PHASE_REASON}")


def run_lane(ports: Ports, lane: Lane, *, phase_cap: int = 2, land_cap: int = 1, land_batch_size: int = 1) -> list[Outcome]:
    """One repository's share of a pass: sweep its initiatives, tell the chair of its stalled items, reconcile, then
    perform its items, oldest first, within the two caps. The caps count per repository, so no repository waits on
    another's turn.

    An item that is waiting stays queued for the next pass. With `land_batch_size` above 1, lands on one parent that
    change no file in common are landed together (`land_batch`); the land cap then counts batches."""
    mine = set(lane.initiatives) | {str(i["initiative"]) for i in lane.items}
    # The alarm first: the sweep queues a failed item again, and the alarm tells a failure apart from a wait by its state.
    for line in [*queue_alarm(ports, initiatives=mine), *sweep(ports, mine)]:
        ports.log(line)
    for initiative in lane.initiatives:
        events = reconcile(ports, initiative)
        cleared = recheck_conflicted(ports, initiative)
        # After the one re-check of a conflict: a land it ended is tried again once its record cleared.
        for line in [*events, *cleared, *requeue_conflict_land(ports, initiative, cleared=bool(cleared))]:
            ports.log(line)
    # After reconcile, which may set a hold; before the lands are chosen: a land held by its record or by the operator
    # stops in `land_initiative` (it closes as waiting), so the claim let go here is not taken up and run again.
    for line in [*release_held_claims(ports, mine), *release_dead_claims(ports, mine)]:
        ports.log(line)
    # An empty refusal whose phase a build run has since merged, or whose initiative landed, is told again next time.
    lander_empty.forget_stale_empty(ports.conn, {i: _phase_states(ports, i) for i in mine})
    outcomes: list[Outcome] = []

    def report(outcome: Outcome) -> Outcome:
        outcomes.append(outcome)
        status = (f"{outcome.item}: {outcome.status}: {outcome.detail}",) if outcome.detail else ()
        # The events say what was done; a land that did not finish also says where it stopped, and why.
        for line in (*outcome.events, *(status if outcome.status != "done" else ())) if outcome.events else status:
            ports.log(line)
        return outcome

    def claimable(kind: str) -> list[Row]:
        return [i for i in ls.claimable(ls.list_items(ports.conn), ports.now()) if i["kind"] == kind and str(i["initiative"]) in mine]

    # A phase merge left waiting (its branch has diverged from origin, a parent phase is not merged) did no work, so it
    # does not use the cap, as a waiting land does not: the oldest items would otherwise sit at the head of the queue
    # every pass and no later phase would ever be reached. Nor does one whose every task is dropped, finished as removed.
    worked = 0
    for item in claimable(ls.PHASE_MERGE):
        if dead_phase(item, ports.tasks(str(item["initiative"]))):
            _finish_dead(ports, item)  # no work: it neither claims nor uses the cap
            continue
        if worked >= max(phase_cap, 0):
            break
        if report(perform(ports, item)).status != "waiting":
            worked += 1
    # Read again: a phase merged just now may have assembled its initiative, which then lands in this same pass.
    lands = claimable(ls.INITIATIVE_LAND)
    worked = 0
    for batch in disjoint_batches(lands, _land_paths(ports, lands) if land_batch_size > 1 else {}, max(land_batch_size, 1)):
        if worked >= land_cap:
            break
        results = land_batch(ports, batch) if len(batch) > 1 else [perform(ports, batch[0])]
        for outcome in results:
            report(outcome)
        # A land left waiting (a pull request a person has yet to merge, checks still running, another land ahead
        # of it) did no work, so it does not use the cap: the next one gets its turn. A batch uses the cap once.
        if any(o.status != "waiting" for o in results):
            worked += 1
    return outcomes


def run_once(ports: Ports, *, phase_cap: int = 2, land_cap: int = 1, land_batch_size: int = 1,
             run_lanes: Callable[[Sequence[Lane]], list[Outcome]] | None = None) -> list[Outcome]:
    """One pass: plan it, then run its lanes. `run_lanes` runs them side by side (`cox lander` gives each repository
    a thread of its own); without it they run here, one after another."""
    planned = plan_pass(ports)
    if run_lanes is not None:
        return run_lanes(planned)
    caps = {"phase_cap": phase_cap, "land_cap": land_cap, "land_batch_size": land_batch_size}
    return [outcome for lane in planned for outcome in run_lane(ports, lane, **caps)]
