"""The contract every chair-loop planner reads: the facts a tick takes and the actions it returns.

Pure shapes and a few pure helpers. No I/O and no harness or store imports. The edge gathers
the facts and executes the actions; the planners in between are pure. `stale_candidates` is
filled in by the facts edge and consumed by the stale planner; `stall_candidates` likewise,
consumed by the stall planner. `tuning` likewise, consumed by the lane-tuning and tier-proposal planners.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, NamedTuple, NotRequired, Protocol, Required, TypedDict
from zoneinfo import ZoneInfo

from agent_tools.chair_decompose_miss import DecomposeMiss
from agent_tools.chair_decompose_streak import DecomposeStreak
from agent_tools.chair_land_backoff import LandRefusal
from agent_tools.chair_land_conflict import LandConflict
from agent_tools.chair_no_progress import NoProgress
from agent_tools.chair_stall_alarm import HeldItem, StallFacts
from agent_tools.intake_pull_policy import PullPolicy
from core.jsontypes import conform

EASTERN = ZoneInfo("America/New_York")  # every time the chair prints for an operator is shown in this zone
STALE_CHECKOUT_CAUSE = "stale_checkout"  # the needs_chair cause for a lane host whose checkout environment is stale
REVIEW_CLOSED_CAUSE = "review_closed"  # the needs_chair cause for a task whose review PR was closed without merging
DEADLOCK_CAUSE = "deferred_land_deadlock"  # the needs_chair cause for a task waiting on an approved task whose land land_at defers
DROPPED_NEED_CAUSE = "need_dropped"  # the needs_chair cause for a need on a dropped task, which no longer blocks
HELD_FILE_CAUSE = "held_file"  # the needs_chair cause for a ticket or intake file the export held as edited by hand
QUARANTINED_CAUSE = "quarantined"  # the cause an open quarantine reports when no attempt names one
DEFAULT_QUARANTINE_HOLD_AFTER = 3  # `chair.quarantine_hold_after` when the profile does not set it


# The chair conversation's view of one initiative (`chair_chat`), which the facts carry as `chat_epics`.
TaskState = Literal["ready", "approved", "done", "quarantined", "dropped", "building"]


class ViewTask(TypedDict):
    id: str
    state: TaskState


class ViewLevel(TypedDict):
    phase: str
    tasks: list[ViewTask]


class EpicView(TypedDict):
    """One initiative as an answer reads it: its tasks by phase, and whether its last run has exited."""

    epic_id: str
    levels: list[ViewLevel]
    exited: bool


class LeaseFacts(TypedDict):
    holder: str
    host: str
    epoch: int
    mine: bool
    released: bool
    stale: bool
    expired: bool  # another holder's takeover window has passed
    until: str  # that window's end, ISO; empty when the holder set none
    lent: NotRequired[bool]  # the live holder has lent the routine ticks; read with .get("lent", False)
    session_held: NotRequired[bool]  # a session holds the lease informally, no takeover window; read with .get("session_held", False)


class SmokeCommandResult(TypedDict):
    """One post-land smoke command's outcome. ok is True when the process exited 0 and 'Traceback'
    does not appear in its combined output; a 120-second timeout counts as not ok, and timed_out marks
    it so the verdict can treat it as inconclusive rather than as evidence the land broke anything."""

    command: list[str]
    ok: bool
    tail: str  # the last lines of the command's combined output
    timed_out: bool


class LandTrigger(TypedDict):
    """A land that qualifies for a post-land smoke: the repo, PR number, and the new origin/main commit."""

    repo: str
    pr: int
    commit: str


class HoldRecord(TypedDict):
    """Recorded when a post-land smoke fails; cause is always 'smoke_failed'."""

    land: LandTrigger
    failing_command: list[str]  # the argv that failed
    tail: str  # the failing command's last 20 lines
    cause: str


class LimitsFacts(TypedDict):
    """Filled in by the edge from a pacing.assess result; nothing here is computed. launch_cap is the verdict tier ceiling."""

    hard_stop: bool
    weekly_fraction: float
    hard_stop_fraction: float
    launch_cap: int
    five_hour_fraction: float | None
    window_start_day: str | None  # the weekly window's start in EASTERN, as `Sun 04:00 EDT`; None when there is no weekly window
    window_source: str  # "meter" when the five-hour figure came from a fresh status-line meter entry, else "est"
    weekly_source: str  # the same reading as window_source, for the weekly figure
    smoke_hold: HoldRecord | None  # a held post-land smoke failure, read without importing chair_smoke.py
    lane_fraction: NotRequired[float]  # the weekly pace verdict's share of max_in_flight; 1.0 when not judged
    weekly_target_fraction: NotRequired[float | None]  # the weekly spend target at this moment; None when not judged
    weekly_pace: NotRequired[str]  # the weekly verdict word: full, reduced, hold or not_judged
    month_fraction: NotRequired[float | None]  # month spend over the monthly budget; absent when the profile has no monthly budget
    month_verdict: NotRequired[str]  # the month's budget.MonthBudget verdict; absent when the profile has no monthly budget
    tier_ceiling: NotRequired[str]  # the go_degraded verdict's tier ceiling, copied onto each launch; absent for every other verdict
    effort_ceiling: NotRequired[str]  # the go_degraded verdict's effort ceiling, copied onto each launch; absent for every other verdict


class HostLanes(TypedDict):
    name: str
    live_runs: int
    capacity: NotRequired[int]
    weight: NotRequired[int]  # a host's share of new placements; absent means the host's capacity
    capabilities: NotRequired[list[str]]  # what the host can run, for example ["go"]; absent means none
    # login_ok and login_checked_at mirror the host row's own login state, read from the store's
    # `hosts` table; on the real row they live inside that row's `versions_json`, never as new
    # `hosts` columns, since that table's own columns belong to a different repository.
    login_ok: NotRequired[bool | None]  # None when never checked
    login_checked_at: NotRequired[str]  # ISO UTC of the last check_login attempt; absent means never


class DispatchFacts(TypedDict):
    """live_runs counts the local machine's live lanes; hosts holds each lane host in order, a capacity replacing max_in_flight for that host.
    local_lanes "decompose" reserves the local lanes for intake decomposes; absent means "any".
    lane_prereqs False turns off the lane-host prerequisite gate (`lane_prereqs`); absent means on."""

    max_in_flight: int
    live_runs: int
    hosts: list[HostLanes]
    local_lanes: NotRequired[str]
    lane_prereqs: NotRequired[bool]


class ApprovedTask(TypedDict):
    id: str
    initiative: str
    repo: str
    phase: str
    phase_done: bool
    needs: list[str]
    run: str  # the newest run whose task record is approved and unlanded; empty when none is
    needs_fetch: bool  # the run is remote and not yet fetched; False without a run
    merged: bool  # the task's PR has merged into the level branch; it still awaits its land
    land_manual: NotRequired[bool]  # the repo sets `land: manual`: a person merges the PR, so no land is planned for the task
    branch_merged: NotRequired[bool]  # the task's commit, or one with its patch id, is on its phase or pr branch; absent is False
    land_at: NotRequired[str]  # where the task's work lands: ticket, level or task; absent is task


class LandingFact(TypedDict):
    """A land the worker is running now, from the action it was submitted with; a key the action lacked is empty."""

    initiative: str
    phase: str
    repo: str


class ReviewPr(TypedDict):
    """An approved task whose review PR the forge is asked about; state is "unknown" when the forge said nothing."""

    initiative: str
    phase: str
    task_id: str
    repo: str
    url: str
    state: Literal["open", "merged", "closed", "unknown"]
    merged_at: str | None


class MergedPr(TypedDict):
    """A merged chair PR and the task ids its body carries."""

    url: str
    repo: str
    task_ids: list[str]


class CarryTask(TypedDict):
    """One approved task commit to cherry-pick; run_seq is higher for a newer run."""

    task: str
    run: str
    host: str
    branch: str  # the run's agents branch
    commit: str  # the newest commit recorded for that task in that run
    needs: list[str]  # task ids it depends on, for ordering
    run_seq: int


class StrandedPhase(TypedDict):
    """A phase with approved work that has not landed."""

    initiative: str
    phase: str
    phase_branch: str
    # One row per approved-but-not-landed task per run holding an approved commit, so a task approved in two runs appears twice.
    approved: list[CarryTask]
    pending: list[str]  # task ids of the phase not yet approved


class PhaseBranch(TypedDict):
    initiative: str
    phase: str
    branch: str
    ahead: int  # commits on the branch that main lacks
    behind: int  # commits on main that the branch lacks
    tip: str


class ReadyTask(TypedDict):
    id: str
    phase: str
    needs: list[str]
    requires: list[str]  # capabilities the ticket's own `requires:` frontmatter field names; empty when it names none


class PhaseFacts(TypedDict):
    """A phase that can start a lane now: its ready tasks and the union of their surfaces."""

    phase: str
    ready_tasks: list[ReadyTask]
    surfaces: list[str]


class LivePhase(TypedDict):
    """One phase of an initiative that has its own live run."""

    initiative: str
    phase: str


class RunningInitiative(TypedDict):
    """A live initiative or one with approved tasks not yet landed; surfaces is the union of the tasks it holds."""

    id: str
    repo: str
    surfaces: list[str]
    phase: NotRequired[str]  # the phase this entry runs; absent means the whole initiative
    live: NotRequired[bool]  # False when the entry exists only for unlanded approvals; a missing key means live
    state: NotRequired[Literal["running", "awaiting_land"]]  # awaiting_land: no live run, only approved unmerged items


class InitiativeFacts(TypedDict):
    id: str
    started: bool
    ready_tasks: list[ReadyTask]
    waiting_tasks: NotRequired[list[ReadyTask]]  # state ready, held back by a need not in `landed`
    landed: set[str]
    dropped_needs: NotRequired[list[str]]  # sorted ids of dropped tasks its unbegun tasks needed; absent means none
    repo: NotRequired[str]  # the repository the initiative launches into; absent means unknown
    # The directory name of `repo`, the key of a host's checkout_env record; absent or "" means unknown.
    repo_dir: NotRequired[str]
    ready_surfaces: NotRequired[list[str]]  # the union of the surfaces of its ready tasks; absent means none
    dag_problem: NotRequired[str]  # the first work-store DAG problem, e.g. "b needs x"; absent means valid
    land_at: NotRequired[str]  # the land_at (ticket, level or task) resolved this tick; old fixtures omit it
    phases: NotRequired[list[PhaseFacts]]  # the phases that can start a lane now; absent means none can, or the initiative's rows were not read
    lane_model: NotRequired[str]  # `phase` when its row was stamped so at decompose (the tick loop never launches it); absent means `task`


class QuarantineFacts(TypedDict):
    task_id: str
    initiative: str
    cause: str
    harness_failures: int  # counted from run history by the edge
    has_patch: bool  # the task record in the store holds a non-blank build.patch
    rescue_failed: bool  # an earlier rescue_failed attempt exists for this task on the current ticket version
    reason: NotRequired[str]  # the newest attempt's stored reason, uncut; absent means none
    causes: NotRequired[list[str]]  # every quarantine cause on the current body, oldest attempt first; absent means just `cause`
    reasons: NotRequired[list[str]]  # each of those attempts' stored reason, in the same order; absent means just `reason`
    run: NotRequired[str]  # the run the remedy command names; absent means unknown
    repo: NotRequired[str]  # the repository the remedy command names; absent means unknown
    task_state_key: NotRequired[str]  # names the harness state the task was quarantined in; absent leaves the quarantine unsorted
    held_objection: NotRequired[str]  # the review objection text holding the task; absent leaves a review quarantine unsorted
    failures: NotRequired[int]  # the task's own failures over every body, stoppages and rescues left out; absent means 0
    tasks: NotRequired[list[dict[str, object]]]  # a stranded entry: every task of the run in row order, each with its task, run and remedy; absent on any other


class EmptyDecomposeFacts(TypedDict):
    """A decomposed intake whose newest decompose run has ended and left the initiative with no stored task items."""

    initiative: str
    run: str  # the initiative's most recent decompose run id
    refusal: NotRequired[str]  # the refusal line from that run's decompose log; absent means none was found


class TodoInitiative(TypedDict):
    """A todo initiative and the state of each of its task rows; an initiative with no task rows has an empty list."""

    id: str
    task_states: list[str]


class PidProbeFact(TypedDict):
    """One remote run's pid probe against a host with a fresh beat."""

    alive: bool
    last_beat_at: str  # ISO-8601 of the host's newest beat


class StaleCandidate(TypedDict):
    """One task the edge has gathered evidence for; matches chair_stale.stale_reason's parameters exactly."""

    initiative: str
    task_id: str
    state: str
    last_file_change: str | None  # ISO timestamp of the newest file touch under the task, or None
    last_run: str | None  # ISO timestamp of the newest run for the task, or None
    last_chair_action: str | None  # ISO timestamp of the newest chair action recorded for the task, or None
    quarantine_non_harness_count: int  # count of non-harness quarantine causes recorded for the task


class HandoffStop(TypedDict):
    """One ticket whose newest attempt stopped on a handoff; the widen planner reads it."""

    initiative: str
    task_id: str
    state: str
    reason: str  # the newest attempt's reason on the ticket's current body
    surfaces: list[str]  # the ticket's surfaces
    widenings: int  # how many widening notes the ticket's body already carries


class LastCall(TypedDict):
    role: str
    task: str
    ts: str


class StallCandidate(TypedDict):
    """One live run, local or remote; matches chair_stall's idle_minutes/started_minutes parameters."""

    run: str
    initiative: str
    local: bool
    started_at: str
    last_call: LastCall | None
    usr1_sent: bool  # a stalled_usr1 action was already recorded for this run


class HostCheck(TypedDict):
    host: str
    ok: bool
    detail: str


class LandWait(TypedDict):
    run: str
    pr: str
    waiting_since: str  # ISO UTC
    checks_started: bool
    forge_status: str | None


class BlockedReady(TypedDict):
    task: str
    unlanded_needs: list[str]  # approved-but-unlanded tasks that are the only unmet needs


class IdleStallInputs(TypedDict):
    free_lanes: int
    ready: int
    queued: int
    last_progress_at: str | None  # ISO UTC of the newest launch, land or node call
    stall_minutes: int
    hosts: list[HostCheck]
    empty_stubs: list[str]  # initiative ids with a stub and no tasks
    lands_waiting: list[LandWait]
    blocked_ready: list[BlockedReady]
    open_signature: str | None  # signature of the idle-stall needs_chair item still open
    open_diagnosis: str | None  # that item's diagnosis text


class HostTuning(TypedDict):
    """One lane host's current lanes and the cartridge's bounds for it."""

    lanes: int  # the host's current lane count
    min_lanes: int  # the cartridge's floor for this host
    max_lanes: int  # the cartridge's ceiling for this host


class MeterFacts(TypedDict):
    """The weekly meter reading the tuning rules compare; nothing here is computed."""

    weekly_fraction_used: float  # the fraction of the weekly allowance used so far
    week_elapsed_fraction: float  # the fraction of the weekly window already elapsed


class TuningFacts(TypedDict):
    """Filled in by the facts edge for the lane-tuning and tier-proposal rules; nothing here is computed."""

    stats: list[dict[str, object]]  # the 7-day stats rows the two rules take
    meter: MeterFacts
    hosts: dict[str, HostTuning]  # host name to its current lanes and the cartridge's min and max
    last_tuned_at: str | None  # ISO of the newest recorded tune_lanes or propose_tiers chair action; None when none


class LandWatch(TypedDict):
    initiative: str
    phase: str
    repo: str
    pr: int | str  # as recorded; a store row may hand the number back as text
    commit: str  # the new main commit of the land


class LandedMain(LandWatch):
    ci: str  # pending, green, red or infra, as `read_main_ci` answered it; infra: the main run failed with no job past setup
    ci_output: str
    smoke: Literal["pending", "ok", "failed"]
    smoke_output: str
    green_after: NotRequired[bool]  # a green main run exists at or after this land's commit; absent means False


class LaunchRecord(TypedDict):
    at: str  # ISO UTC timestamp of a launch
    kind: str  # "launch_epic" or "relaunch"


class RunRecord(TypedDict, total=False):
    """One run's outcome, newest first in its list; a missing key reads as "" or False."""

    run_id: str
    quarantined: bool
    reason: str
    body: str
    main_head: str


class LaunchHistory(TypedDict, total=False):
    launches: list[LaunchRecord]
    runs: list[RunRecord]
    body: str  # the initiative's current body hash; absent means ""
    main_head: str  # the current main head; absent means ""


class LeaseRefusalStreak(TypedDict):
    first_at: str  # ISO ts of the oldest lease_held launch row in the streak
    last_at: str  # ISO ts of the newest
    holder_run: str  # the holder the newest parseable row's reason names


class QueueFile(TypedDict):
    """One exported task ticket: its store hash from the last export, and the text of its file on disk. Either may be None."""

    task_id: str
    stored_hash: str | None
    file_text: str | None


class HeldFile(TypedDict):
    """One file the last board export held as edited by hand: its workspace path, the initiative its path names ("" for
    an intake), the reason, the blob id of the text it holds, and a one-line summary of how it differs from its export,
    as `queue_export.read_held_record` reads them."""

    path: str
    initiative: str
    reason: str
    blob: str
    diff_summary: NotRequired[str]  # "" for a record written before the summary existed


class HeldTask(TypedDict):
    """A task a person must decide on: its store row is `blocked` and its hold reason starts `needs you:`."""

    initiative: str
    task_id: str
    phase: str
    reason: str  # the hold reason, mark included


class PhaseTasks(TypedDict):
    """Every task of a phase that holds an approved or a quarantined task, as (id, state) in the phase's order."""

    initiative: str
    phase: str
    tasks: list[tuple[str, str]]


class EpicInitiative(TypedDict):
    id: str
    landed: bool


class EpicFacts(TypedDict):
    """One record of `core.epics.rollup`: an epic with its initiatives and how many have landed."""

    id: str
    title: str
    target_branch: str | None
    initiatives: list[EpicInitiative]
    landed: int
    total: int
    complete: bool


class SteerPolicy(TypedDict):
    limit: int  # most initiatives that may hold one file at once, the candidate included
    serial: list[str]  # always-serial paths; an entry ending in `/` covers everything under it


class MergeQueueFacts(TypedDict):
    batch_size: int  # at least 2; a batch_size of 1 leaves the key out of Facts
    wait_s: float  # seconds the queue waits for a full batch


class ApprovalHold(TypedDict):
    initiative: str
    repo: str
    task_id: str
    run: str
    ticks: int  # ticks the approval has been unlanded without merging


class SchedulePhase(TypedDict):
    id: str
    status: Literal["ready", "waiting", "blocked", "running"]  # running only when a live run holds the phase
    parents: list[str]  # phase ids of the same initiative that must finish first
    size: str  # "" when no task states one
    mix: str  # the phase's `requires:` capabilities joined by "+", or "plain"
    surfaces: list[str]


class ScheduleInitiative(TypedDict):
    id: str
    priority: int
    repo: str
    phases: list[SchedulePhase]


class ScheduleHost(TypedDict):
    name: str
    lanes: list[str]  # one entry per lane
    local: bool
    repos: list[str]  # empty: capable of every repo


DurationRecord = dict[str, str]  # the keys `chair_schedule_durations` reads: size, mix, build_start, approve_time


class ScheduleRunning(TypedDict):
    initiative: str
    phase: str
    host: str
    lane: str  # a lane name of that host; the facts assign it, the run store does not record it


class ScheduleInputs(TypedDict):
    """The arguments of `chair_schedule.plan_schedule` minus the clock, as plain data. `running` lists live phases
    with the host and lane they hold; their finish is not carried, so the planner treats each as overdue."""

    initiatives: list[ScheduleInitiative]
    records: list[DurationRecord]
    hosts: list[ScheduleHost]
    mode: str
    load: dict[str, int]  # host name to live runs
    target: str | None  # ISO release target a work item states; None when none does
    running: NotRequired[list[ScheduleRunning]]


class ScheduleUpdatedAction(TypedDict):
    """The `action` of `dash_feed_schedule_v1.json`: `schedule` is `chair_schedule._body`."""

    kind: Literal["schedule_updated"]
    schedule: dict[str, object]


class LandFailStreak(TypedDict):
    """The newest failed land_phase or merge_level outcome of a phase, and the consecutive ticks it repeated."""

    initiative: str
    phase: str
    kind: Literal["land_phase", "merge_level"]
    reason: str
    ticks: int


class WronglyReleased(TypedDict):
    """A task the approval hold released while its work was merged on its phase branch."""

    initiative: str
    task_id: str


class AwaitingFetch(TypedDict):
    """A store quarantine that waits for its initiative's later remote run to be fetched, which may hold a newer attempt."""

    initiative: str
    task_id: str
    run: str  # the unfetched remote run


class RemoteUnfetched(dict[str, str]):
    """The `remote_unfetched` map, plus the initiatives among it whose newest unfetched run is a decompose."""

    def __init__(self, unfetched: dict[str, str], decompose: list[str]) -> None:
        super().__init__(unfetched)
        self.decompose = decompose


class QueueLeases(NamedTuple):
    """One read of the queue workers' kind leases (C3, `chair_read_queues.QueueLeasesReader`)."""

    leases: Mapping[str, str] | None  # kind to its lease's expires_at; None when the read failed
    now: str  # the store's clock at the read; "" when it failed
    seen: bool  # a chair:<kind> lease row has been read in this process
    failing_s: float  # seconds the read has been failing; 0.0 when it answers


@dataclass(frozen=True)
class LandFreeze:
    """The operator's land freeze (`chair_land_freeze`): no land runs until `expires_at`, for `reason`."""

    reason: str
    expires_at: datetime


class PhaseQueueFacts(TypedDict):
    """The store's `phase_queue` rows as read this tick, and whether the lane-prerequisite gate is on, which makes
    every queued phase require `docker` (`chair_phase_queue.requirements`)."""

    rows: list[dict[str, object]]
    readable: bool  # False when `phase_queue` could not be read: `rows` is empty and nothing may be written to it
    lane_prereqs: bool
    phase_initiatives: list[str]  # every initiative whose store row is stamped `lane_model: phase`, ready work or not
    closed: list[str]  # the initiatives whose store row is done or dropped
    tasks: NotRequired[list[dict[str, object]]]  # the phase initiatives' task rows, with state and merged_commit
    rollups: NotRequired[list[dict[str, object]]]  # their roll-up step rows (`store_phases.rollup_rows`), oldest first
    records: NotRequired[list[dict[str, object]]]  # their landing records, for the initiative review (D2)
    initiative_rounds: NotRequired[dict[str, list[dict[str, object]]]]  # each one's own review rounds (phase '')
    releases: NotRequired[dict[str, str]]  # initiative to its `target_release`, from its intake or its own row
    # initiative to its explicit priority (`work_items.priority`, higher first): the docket's, `cox route priority`
    priorities: NotRequired[dict[str, int]]
    kinds: NotRequired[dict[str, str]]  # initiative to its intake's `kind` (`core.intake.KINDS`): a hotfix or bug goes first


class Facts(TypedDict):
    lease: LeaseFacts
    limits: LimitsFacts
    stale_days: int  # resolved chair.stale_days profile value, default 7; filled in by the edge
    host_load_ceiling: NotRequired[float | None]  # resolved chair.host_load_ceiling fraction; absent means no ceiling
    dispatch: DispatchFacts
    approved: list[ApprovedTask]
    initiatives: list[InitiativeFacts]
    quarantines: list[QuarantineFacts]
    stale_candidates: list[StaleCandidate]  # gathered by the facts edge, consumed by the stale planner
    stall_candidates: list[StallCandidate]  # one entry per currently live run, local and remote; a later task fills it
    intake: list[str]  # oldest first
    work_store_ready: bool
    sources_configured: bool
    profile_stale: NotRequired[bool]  # this tick's profile re-read failed and the last good value was kept; absent means False
    chair_queues: NotRequired[list[str]]  # sorted kinds profile chair.queues moves to a queue worker (chair_kinds); absent means none
    queue_leases: NotRequired[dict[str, str] | None]  # kind to its worker lease's expires_at (store clock); None when unreadable; absent means none
    queue_lease_now: NotRequired[str]  # the store's clock when queue_leases was read
    queue_leases_seen: NotRequired[bool]  # a chair:<kind> lease row has been read in this process; absent means False
    queue_leases_failing_s: NotRequired[float]  # seconds the leases read has been failing; 0 when it answers
    drafts: int  # initiatives waiting for approval
    # An initiative's newest run is remote and unfetched: a `<run>.remote.json` beside the runs
    # directory with no local run directory or log for that run id. Maps the initiative id to
    # that run id. Absent when the newest run is local, is a fetched remote run, or there is no run.
    remote_unfetched: dict[str, str]
    remote_unfetched_decompose: NotRequired[list[str]]  # sorted initiatives whose newest unfetched run is a decompose; absent means []
    # Store quarantines held back until a later remote run of their initiative is fetched (`chair_facts.awaiting_fetch`);
    # the status line names each one. Absent means none.
    awaiting_fetch: NotRequired[list[AwaitingFetch]]
    missing_repos: NotRequired[list[str]]  # sorted repository paths newly seen missing this tick
    last_housekeeping_at: str | None  # ISO UTC of the newest recorded housekeeping action; None when the store has none
    housekeeping_hours: float  # period in hours; the edge fills it from profile chair.housekeeping_hours, default 24
    run_exited: dict[str, bool]  # initiative to whether its newest run is exited or quarantined in the run store; absent is False
    schema_deaths: dict[str, list[str]]  # initiative to its newest two run ids, present only when both exited and died on the schema-version cause
    # An entry means that run's host has been unreachable for at least ten minutes and the run has no exit record in the store.
    lost_runs: dict[str, str]
    # An entry only for a remote run whose host has a fresh beat and whose pid was probed; a stale host or a failed or timed-out probe has none.
    pid_probe: dict[str, PidProbeFact]
    empty_decompose: list[EmptyDecomposeFacts]  # decomposed intakes whose ended decompose run left zero stored task items
    # An intake path, as it appears in `intake`, to its empty-decompose streak; only intakes at the limit. Absent means {}.
    decompose_streaks: NotRequired[dict[str, DecomposeStreak]]
    # An intake path to why a decompose of it is still in flight (`chair_decompose_flight`); only those that are. Absent means {}.
    decompose_in_flight: NotRequired[dict[str, str]]
    # An intake path to the run that wrote its task items over SETTLE_S ago while the intake row stayed queued. Absent means {}.
    decompose_queued_after_rows: NotRequired[dict[str, str]]
    # An intake path to why its recorded repo is unusable (`chair_decompose_repo`), reported or not. Absent means {}.
    decompose_bad_repo: NotRequired[dict[str, str]]
    # Intake paths whose decompose_bad_repo needs_chair is already in the action log. Absent means [].
    decompose_bad_repo_reported: NotRequired[list[str]]
    # `<intake path>|<run>` of each decompose_queued_after_rows needs_chair already in the action log. Absent means [].
    decompose_queued_after_rows_reported: NotRequired[list[str]]
    # `<initiative>|<newest run id>` of each decompose_stalled needs_chair already in the action log. Absent means [].
    decompose_stalled_reported: NotRequired[list[str]]
    # An intake path to its run of decompose launches that found no idea file, read from the action log. Absent means {}.
    decompose_misses: NotRequired[dict[str, DecomposeMiss]]
    # The same paths to the intake's fingerprint now; a path missing here is never skipped. Absent means {}.
    decompose_miss_fingerprints: NotRequired[dict[str, str]]
    # `<intake path>|<fingerprint>` of each decompose_missing_idea needs_chair already in the action log. Absent means [].
    decompose_misses_reported: NotRequired[list[str]]
    # Host name to the checkout_env record in that host's versions_json; {} for a host whose beat lacks it. Absent means {}.
    host_env: NotRequired[dict[str, dict[str, object]]]
    # `<host>|<repo>` of each stale_checkout needs_chair already in the action log. Absent means [].
    env_stale_reported: NotRequired[list[str]]
    # Each initiative's newest run's host, "" meaning the local machine; an initiative absent here has no run yet.
    newest_run_host: dict[str, str]
    # An initiative with unfinished work from its newest run (a carried partial phase or an approved task not yet
    # landed) maps to that run's host, "" meaning this machine; nothing consumes this yet.
    home: dict[str, str]
    run_hosts: NotRequired[dict[str, str]]  # run id to the host name that ran it; a local run is absent; absent means {}
    review_prs: NotRequired[list[ReviewPr]]  # approved tasks awaiting a review PR; absent means none
    merged_prs: NotRequired[list[MergedPr]]  # merged chair PRs with the task ids their bodies carry; absent means none
    landing: NotRequired[list[LandingFact]]  # lands in progress on the land worker; absent means none
    running: NotRequired[list[RunningInitiative]]  # initiatives with a live lane on any machine; absent means none
    live_phases: NotRequired[list[LivePhase]]  # phases with their own live run; absent means no phase runs live
    # Keyed `<candidate>|<other>`: the count of consecutive prior deferrals for that ordered pair; absent means 0.
    steer_streaks: NotRequired[dict[str, int]]
    approval_holds: NotRequired[list[ApprovalHold]]  # absent means none
    wrongly_released: NotRequired[list[WronglyReleased]]  # tasks the hold released while merged on their phase branch; absent means none
    steer_policy: NotRequired[SteerPolicy]  # absent means strict: limit 1, no serial paths
    # Each initiative's newest waiting row as `<phase>|<quarantined>|<awaiting_land>`, until a later launch of it.
    waiting_reported: NotRequired[dict[str, str]]  # absent means {}
    pull_age_s: NotRequired[float | None]  # seconds since the newest `pull` chair action; None or absent means no pull yet
    pull_policy: NotRequired[PullPolicy]  # the team cartridge's `intake.pull` and `intake.pull_label`; absent means on
    stranded: NotRequired[list[StrandedPhase]]  # phases with approved work not landed; absent means none
    phase_branches: NotRequired[list[PhaseBranch]]  # phase branches against main; absent means none
    idle_stall: IdleStallInputs  # idle-lanes stall inputs; a later task fills it
    tuning: NotRequired[TuningFacts]  # filled in later by the facts edge; absent means no tuning inputs
    landed_main: NotRequired[list[LandedMain]]  # lands whose main commit is being watched; absent means none
    epics: NotRequired[list[EpicFacts]]  # `core.epics.rollup` records; absent or empty means no epic
    # Keyed by initiative, oldest first, each entry "reverted" or "held"; absent means {}.
    land_outcomes: NotRequired[dict[str, list[str]]]
    # The facts edge fills it, the widen planner consumes it, and the widen_ticket executor consumes the action.
    handoff_stops: NotRequired[list[HandoffStop]]  # tickets stopped on a handoff; absent means none
    queue_files: NotRequired[list[QueueFile]]  # exported task tickets with their stored hash and file text; absent means none
    held_files: NotRequired[list[HeldFile]]  # files the last board export held; absent means none
    held_initiatives: NotRequired[list[str]]  # sorted ids of held initiatives; absent means none
    deferred_initiatives: NotRequired[dict[str, str]]  # initiative id to target release, while the umbrella is below it; absent means none
    # `<path>|<blob>` of each held_file needs_chair already in the action log, so each held text is reported once. Absent means [].
    held_reported: NotRequired[list[str]]
    # `<initiative>|<need>` of each need_dropped needs_chair already in the action log, so each dropped need is reported once.
    # Absent means [].
    dropped_need_reported: NotRequired[list[str]]
    # `<initiative>|<sorted stale task ids>` of each stale_to_draft in the action log that a later tick would only repeat
    # (done, or refused as held or as one the export restores), so one stale set is drafted or refused once. Absent means [].
    stale_drafts_reported: NotRequired[list[str]]
    # The launch budget's inputs, keyed by initiative id; absent means no history. The default limit applies when
    # max_launches_per_hour is absent.
    launch_history: NotRequired[dict[str, LaunchHistory]]
    # Per initiative, the current run of lease_held launch rows in the launch window. Absent key or initiative means no streak.
    lease_refusals: NotRequired[dict[str, LeaseRefusalStreak]]
    max_launches_per_hour: NotRequired[int]
    # `chair.quarantine_hold_after`: the task's own failures at which it is held for a person, not triaged; 0 never holds
    # on the count. Absent means 3.
    quarantine_hold_after: NotRequired[int]
    held_tasks: NotRequired[list[HeldTask]]  # tasks held for a person with the `needs you:` mark; absent means none
    # chair_no_progress.no_progress_facts: initiative to its repeated runs (newest first) and `needs you:` hold reason. Absent means {}.
    no_progress: NotRequired[dict[str, NoProgress]]
    # chair_stall_alarm.stall_facts: the land, launch and failure-streak facts the stall alarm reads, and the stalls it
    # has raised and not cleared. Absent means no alarm is planned.
    stall_alarm: NotRequired[StallFacts]
    merge_queue: NotRequired[MergeQueueFacts]  # the profile's enabled merge queue; absent means the queue is off
    # `<run1>|<run2>` of each relaunch_loop needs_chair already in the action log. Absent means [].
    relaunch_loop_reported: NotRequired[list[str]]
    # chair_sort keys already acted on: `<task>:<state key>` for a rebuild, an objection hash for an annotation,
    # `triage:`, `hold:` and `announced:` keys for a triage request, a hold and a hold's one courier entry. Absent means none.
    handled_keys: NotRequired[list[str]]
    # Land refusals still counted: refused or failed land_phase rows since the key's last landed row. Absent means [].
    land_refusals: NotRequired[list[LandRefusal]]
    land_fail_streaks: NotRequired[list[LandFailStreak]]  # per (initiative, phase), the run of identical failed-land reasons; absent means none
    no_run_streaks: NotRequired[dict[str, int]]  # approved task id to its consecutive no_run needs_chair ticks; absent means {}
    # Squash conflicts a retry would repeat: the run's newest squash_phase stop, its branch and main unmoved. Absent means [].
    land_conflicts: NotRequired[list[LandConflict]]
    land_heads: NotRequired[dict[str, str]]  # `<initiative>/<phase>` to the phase branch tip, for refused phases only. Absent means {}.
    phase_tasks: NotRequired[list[PhaseTasks]]  # per phase with an approved or a quarantined task, every task's state; absent means none
    # `<run>:<phase>` of each approved task's run and phase that has a phase record. Absent means unknown: plan land_phase.
    phase_records: NotRequired[list[str]]
    # Each initiative row in state todo with its task rows' states, in row order; absent means none. `plan_close_initiatives` plans a close_initiative for each finished one.
    todo_initiatives: NotRequired[list[TodoInitiative]]
    chat_epics: NotRequired[list[EpicView]]  # each open initiative's tasks by phase, for the chair's answers; absent means none
    schedule_inputs: NotRequired[ScheduleInputs]  # the scheduler's inputs; absent means the edge did not read them
    # The previous tick's `chair_schedule.schedule_feed` form; absent means none was read, so the schedule is announced.
    previous_schedule_feed: NotRequired[dict[str, object]]
    # The store's `hosts` rows, each with its `versions_json`, for the login watch and placement. Absent means none.
    login_hosts: NotRequired[list[Mapping[str, object]]]
    land_freeze: NotRequired[LandFreeze]  # the operator's land freeze, when one is set; absent means lands run
    phase_queue: NotRequired[PhaseQueueFacts]  # the stored phase queue; absent means it was not read and nothing is queued


class ActionKind(StrEnum):
    """Every kind of action a planner returns. A member equals its value as a string, so an action read back from
    the JSON action log, whose kind is a plain string, compares and dispatches the same as one a planner built."""

    STANDBY = "standby"
    TAKE_LEASE = "take_lease"
    FETCH = "fetch"
    FETCH_EXIT = "fetch_exit"
    LAND = "land"
    LAND_PHASE = "land_phase"
    CLEAR_BRANCHES = "clear_branches"
    RELAUNCH = "relaunch"
    RETRY = "retry"
    RESCUE = "rescue"
    NEEDS_CHAIR = "needs_chair"
    LAUNCH_EPIC = "launch_epic"
    LAUNCH_DECOMPOSE = "launch_decompose"
    PULL = "pull"
    HOUSEKEEPING = "housekeeping"
    STALE_TO_DRAFT = "stale_to_draft"
    RELEASE_APPROVALS = "release_approvals"
    RESTORE_APPROVALS = "restore_approvals"
    MARK_LOST = "mark_lost"
    CHECK_LOGIN = "check_login"
    PROBE_HOST = "probe_host"
    STALLED_USR1 = "stalled_usr1"
    STALLED_STOP = "stalled_stop"
    REVIEW_LANDED = "review_landed"
    STEER_CLEAR = "steer_clear"
    CARRY_PHASE = "carry_phase"
    REBASE_PHASE = "rebase_phase"
    TUNE_LANES = "tune_lanes"
    PROPOSE_TIERS = "propose_tiers"
    REVERT_LAND = "revert_land"
    RERUN_MAIN = "rerun_main"
    WIDEN_TICKET = "widen_ticket"
    PARTIAL_LAND = "partial_land"
    LAND_BATCH = "land_batch"
    PULL_WORKSPACE = "pull_workspace"
    WAITING = "waiting"
    DEFERRED = "deferred"
    UNLAUNCHED = "unlaunched"
    CLOSE_INITIATIVE = "close_initiative"
    FINISH_TASK = "finish_task"
    CLOSE_MERGED_TASK = "close_merged_task"
    SCHEDULE_UPDATED = "schedule_updated"
    REQUEUE_TASK = "requeue_task"
    REBUILD_QUARANTINED = "rebuild_quarantined"
    ANNOTATE_OBJECTION = "annotate_objection"
    REQUEST_TRIAGE = "request_triage"
    HOLD_TASK = "hold_task"
    ANNOUNCE_HOLD = "announce_hold"
    HOLD_INITIATIVE = "hold_initiative"
    STALL_ALARM = "stall_alarm"
    STALL_CLEAR = "stall_clear"
    QUEUE_PHASES = "queue_phases"
    APPROVE_PHASE_TASKS = "approve_phase_tasks"
    PYTEST_TMP_SWEEP = "pytest_tmp_sweep"  # recorded by the executor after a tick's actions; no planner plans it


class Action(TypedDict, total=False):
    """mark_lost only records the loss to the chair's own action log: it is never an attempt against a
    task, and by construction never touches the attempts table, so it never counts toward
    harness_failures or any retry cap. check_login carries host, performs an ssh call and a store
    write, and like mark_lost never touches the attempts table. probe_host carries host, performs one ssh
    connect and may write the hosts row. needs_chair carries either
    initiative and cause, or host and cause when the entry names a lane host rather than an
    initiative; when host is present cause is "login_lapsed" or "stale_checkout" and there is no initiative key.
    A "lane_prereqs" needs_chair carries host and reason: the smoke-gate checks that host failed (`lane_prereqs`).
    A "run_lost" needs_chair carries initiative, phase, claim_epoch, worker, run, reason and command: a phase claim that
    lapsed with nobody taking it over (`chair_phase_queue.lost_runs`), recorded only when its mark changed the row.
    A "lane_gave_up" needs_chair carries initiative, phase, reason and command: a phase whose lanes gave their claim up
    under a held claim until the episode's refunds were spent (`chair_phase_queue.gave_up_alarms`), told once.
    A stale_checkout needs_chair also carries repo, the repo directory name keyed in the host's checkout_env record.
    review_landed carries initiative, phase, task_id, repo, url and merged_at. steer_clear carries
    initiative, other and paths: the launch of initiative is deferred because it shares paths with other.
    A steer_clear between two phases of one initiative also carries phase and other_phase, and other is the same initiative.
    carry_phase carries initiative, phase, pr_branch and picks; rebase_phase carries initiative, phase, branch,
    tip and base. tune_lanes carries host, from_lanes, to_lanes, reason and evidence. propose_tiers carries
    proposals and body and is propose-only: no action kind applies a tier or model change.
    revert_land carries initiative, phase, repo, pr, commit and reason.
    rerun_main carries initiative, phase, repo and commit.
    widen_ticket carries initiative, task_id, paths, additions and reason. release_approvals carries initiative,
    task_ids and reason and runs no command: the tickets go back to ready. restore_approvals carries initiative, task_ids
    and reason like release_approvals: the tasks the hold wrongly released go back to approved; it is planned only,
    and executing it is a later task. partial_land carries initiative, phase,
    task_ids and quarantined: the approved tasks of a phase whose other tasks are all quarantined, done or dropped;
    the plan adds repo, task_runs and run (the newest of task_runs) for the loop's task lands. land_batch carries sources,
    batch_size and wait_s: the phases the merge queue lands together. A relaunch_loop needs_chair carries
    initiative, cause and a reason naming both quarantined run ids. waiting carries initiative, phase, quarantined and
    awaiting_land and runs no command. deferred carries initiative, phase and land_at and runs no command: the land waits for
    the granularity land_at names. unlaunched carries initiative and reason, runs no command and writes no row.
    close_initiative carries initiative and state (done or dropped).
    close_merged_task carries initiative, task_id, pr (the merged PR's url) and repo; it is planned only, and executing it is a later task.
    unlaunched carries initiative and reason and runs no command: why a ready initiative was not launched.
    requeue_task carries initiative, phase, task_id, reason and epoch; it is declared here and not yet planned or executed.
    rebuild_quarantined carries initiative, task_id and key (the chair_sort state key); it clears branches onto current main, then relaunches.
    annotate_objection carries initiative, task_id, objection (the objection text) and key (its chair_sort hash); the
    planner no longer plans it, a failure that needs a tweak goes to the model's triage instead.
    request_triage carries initiative, task_id, cause, reason and key (`triage:<task>:<run>`): the store row is flagged
    for triage and set back to ready, so the next run triages it before any rebuild.
    hold_task carries initiative, task_id, cause, reason (starting `needs you:`) and key (`hold:<task>:<run>`): the store
    row takes the reason and moves to blocked. announce_hold carries initiative, task_id, reason and key: one courier
    entry for a held task. hold_initiative carries initiative, cause (`no_progress`), reason (starting `needs you:`) and key
    (`no_progress:<initiative>:<newest run>`): the initiative row and file are held with the reason, and one courier entry goes out.
    queue_phases carries changes and reason: the `phase_queue` rows the chair writes for ready phases of phase-model initiatives."""

    kind: Required[ActionKind]  # every action names its kind; the other keys depend on it
    tier_ceiling: str  # a launch under a go_degraded verdict: the tier ceiling the verdict set; `argv_for` passes it as --tier-ceiling
    effort_ceiling: str  # a launch under a go_degraded verdict: the effort ceiling the verdict set; `argv_for` passes it as --effort-ceiling
    epoch: int | None
    queue_kind: str  # C3, C4: the tick marks an action a queue worker could run (`chair_kinds.QUEUE_KINDS`); its perform rechecks that lease
    status: str  # a recorded action line carries the outcome the executor wrote
    task_id: str
    repo: str
    run: str  # a land or fetch names the run that holds the approved record; a fetch_exit or mark_lost names the lost run; a land_phase names the run whose phase-mode land command performs it
    initiative: str  # retry, rescue and land_phase carry initiative (land_phase carries no task_id); a stale_to_draft, mark_lost, carry_phase or rebase_phase names the initiative
    phase: str  # a land_phase names the phase it lands; a carry_phase or rebase_phase names the phase it works on; a merge_level names its level's phase
    cause: str
    intake_ids: list[str]
    intake: str  # a decompose_missing_idea needs_chair names the intake path it skips
    idea_missing: str  # a failed launch_decompose names the idea path the launch found no file at
    sync_failed: str  # a failed launch_decompose names the launch's repo sync-failure line
    fingerprint: str  # that launch, and a decompose_missing_idea needs_chair, name the intake's fingerprint then
    holder: str
    host: str
    until: str  # a standby names when the holder's takeover window ends
    reason: str  # a take_lease over an expired takeover says so; a stale_to_draft carries its stale_reason string; a quarantine needs_chair or a widen_ticket carries the trimmed reason, at most 600 characters
    remedy: str  # a quarantine needs_chair names the remedy kind choose_remedy picks for its cause
    command: list[str]  # a quarantine needs_chair carries the argv remedy_for returns for that remedy
    objection: str  # an annotate_objection's review objection text
    key: str  # a rebuild_quarantined, annotate_objection, request_triage, hold_task or announce_hold's chair_sort handled key
    stale_tasks: list[str]  # a stale_to_draft names the task ids found stale
    since: str  # a stale_to_draft names the ISO timestamp the staleness was detected; a stall_alarm or stall_clear, when its stall began
    stall: str  # a stall_alarm or stall_clear: the stall's key (chair_stall_alarm.Stall)
    subject: str  # a stall_alarm or stall_clear: the initiative or task its courier entry points at
    detail: str  # a stall_alarm or stall_clear: what stalled, in words; the recorded reason is the executor's own
    quiet: bool  # a stall_clear for a same-failure streak that went quiet, or for an idle spell that ended: it closes the stall and tells no one
    held: list[HeldItem]  # an idle_held stall_alarm: each held item, its hold reason and the command that releases it
    seq: int  # a stall_alarm or stall_clear: how many of its kind the stall was told in before (chair_stall_alarm.told_counts)
    carry: list[str]  # the phases a clear_branches keeps and merges main into
    url: str  # a review_landed names the review PR
    merged_at: str | None  # a review_landed names when that PR merged
    other: str  # a steer_clear names the running initiative it steers clear of
    other_phase: str  # a steer_clear names the phase of the running entry it steers clear of, when that entry has one
    partner_state: str  # a steer_clear may carry the state of that entry: running or awaiting_land
    paths: list[str]  # a steer_clear names the shared paths; a widen_ticket names the repo-relative files to add to surfaces
    task_ids: list[str]  # a partial_land names the approved task ids it would land, in phase order
    quarantined: int  # a partial_land or waiting counts the phase's quarantined tasks
    awaiting_land: int  # a waiting counts the phase's approved tasks not yet landed
    task_runs: dict[str, str]  # a partial_land or land_phase maps each approved task id to the run holding its approved record; "" when unknown
    sources: list[dict[str, object]]  # a land_batch lists the phases it lands together, each a dict of initiative, phase, run and task_runs
    batch_size: int  # a land_batch names the merge queue's batch_size
    wait_s: float  # a land_batch names the merge queue's wait_s
    pr_branch: str  # a carry_phase names the branch its pull request is opened from
    picks: list[CarryTask]  # a carry_phase lists the commits to cherry-pick, in order
    branch: str  # a rebase_phase names the phase branch it rebases
    tip: str  # a rebase_phase names the tip being replaced, for the backup ref
    base: str  # a rebase_phase names the commit or ref it rebases onto
    from_lanes: int  # a tune_lanes names the host's lane count before the change
    to_lanes: int  # a tune_lanes names the lane count it sets
    evidence: dict[str, object]  # a tune_lanes carries the stats and meter figures that justify the change
    proposals: list[dict[str, object]]  # a propose_tiers lists one entry per role
    body: str  # a propose_tiers carries the rendered inbox text
    pull_label: str  # a pull under the cartridge's explicit mode names the label; `argv_for` passes it as --label
    pr: int | str  # a revert_land names the number of the pull request whose land turned main red; a close_merged_task names the merged PR's url
    commit: str  # a revert_land names the new main commit of that land
    additions: list[str]  # a widen_ticket names the addition for each path, same order and length as paths
    state: str  # a close_initiative names the state to move the initiative to: done or dropped
    epic: str  # the initiative a published event is about
    land_at: str  # a deferred names the land_at of its initiative
    event: str  # the event an action publishes, for example needs_attention
    fields: dict[str, str]  # the fields of a published event
    topic: str  # the topic a published event is filed under
    back_at: str  # a host_back needs_chair names when the host came back
    signature: str  # a needs_chair for an idle stall or a deferred-land deadlock names the open signature it reports
    path: str  # a needs_chair for a held file names the file
    blob: str  # a needs_chair for a held file names the file's blob, so the same hand edit is reported once
    need: str  # a need_dropped needs_chair names the dropped task the initiative needed, so each is reported once
    schedule: dict[str, object]  # a schedule_updated carries `chair_schedule._body`, written whole to the schedule file
    head: str  # a land_phase names its phase branch's tip just before the land, when the branch resolves
    changes: list[dict[str, object]]  # a queue_phases carries its phase_queue writes (`chair_phase_queue.changes`)
    # a lost run's (or a spent refund's) queue_phases carries the needs_chair recorded only when its one mark changed the row
    notice: Action
    approvals: list[dict[str, str]]  # an approve_phase_tasks carries {initiative, phase, task_id, commit} per task
    claim_epoch: int  # a run_lost needs_chair names the epoch of the phase claim that lapsed (`chair_phase_queue.lost_runs`)
    worker: str  # and the worker that held it


class PlanLands(Protocol):
    def __call__(self, facts: Facts) -> list[Action]:
        """plan_lands(facts) -> list[action]: land and clear_branches for approved tasks."""
        ...


class PlanRecover(Protocol):
    def __call__(self, facts: Facts) -> list[Action]:
        """plan_recover(facts) -> list[action]: relaunch, retry, rescue and needs_chair for quarantines."""
        ...


class PlanFill(Protocol):
    def __call__(self, facts: Facts, free_lanes: int, withheld: frozenset[str] = frozenset()) -> list[Action]:
        """plan_fill(facts, free_lanes, withheld) -> list[action]: launch_epic, launch_decompose and pull; withheld launch no epic."""
        ...


class PlanTick(Protocol):
    def __call__(self, facts: Facts, now: datetime | None = None) -> list[Action]:
        """plan_tick(facts, now) -> list[action]: the whole tick, lease first, then lands, recover and fill, then at most one housekeeping when now is given."""
        ...


def action_from_store(raw: object) -> Action:
    """Pure. An action read back from disk or the store as an `Action`: `ShapeError` when it is not an object, names
    no kind or a kind that is not an `ActionKind`, or carries a key `Action` names with a value of the wrong type."""
    return conform(Action, raw, "action")


# The keys of `Action` whose value is a str.
ActionText = Literal[
    "status", "task_id", "repo", "run", "initiative", "phase", "cause", "intake", "idea_missing", "sync_failed", "fingerprint", "holder",
    "host", "until", "reason", "remedy", "objection", "key", "since", "stall", "subject", "detail", "url", "other",
    "other_phase", "partner_state", "pr_branch", "branch", "tip", "base", "body", "commit", "state", "epic", "land_at",
    "event", "topic", "back_at", "signature", "path", "blob", "head",
]


def action_text(action: Action, key: ActionText) -> str:
    """Pure. The str `key` that the action's kind always carries; KeyError, as `action[key]` raised, when it is absent."""
    value = action.get(key)
    if value is None:
        raise KeyError(key)
    return value


def stamp(action: Action, epoch: int) -> Action:
    return {**action, "epoch": epoch}


def is_fenced(action: Action, current_epoch: int) -> bool:
    """True when the action was planned under a different lease epoch, or carries none."""
    return action.get("epoch") != current_epoch
