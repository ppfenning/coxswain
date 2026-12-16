"""Compose one chair tick: the lease first, then each kind of work (watch, land, decompose, quarantine, launch,
housekeeping) planned on its own and laid out in the tick's order, under the limits gate.

Pure. Takes the facts and the tick's clock, returns actions each stamped with the lease epoch. No I/O.
"""
import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from agent_tools import (
    chair_approval_restore,
    chair_kinds,
    chair_launch_why,
    chair_lease_refusal,
    chair_login_watch,
    chair_plan_prune,
    chair_stall,
    chair_steer_cycle,
    lane_prereqs,
)
from agent_tools.chair_carry import plan_carry
from agent_tools.chair_decompose_flight import QUEUED_AFTER_ROWS_CAUSE
from agent_tools.chair_decompose_miss import DecomposeMiss, escalation_reason, is_skipped, needs_escalation
from agent_tools.chair_decompose_repo import BAD_REPO_CAUSE
from agent_tools.chair_decompose_streak import stalled_reason
from agent_tools.chair_idle_ready import plan_idle_ready
from agent_tools.chair_idle_stall import diagnose, is_stalled
from agent_tools.chair_no_progress import plan_no_progress
from agent_tools.chair_phase_queue import phase_model_ids, withhold_old_model
from agent_tools.chair_phase_queue import plan as plan_phase_queue
from agent_tools.chair_plan_fill import (
    HostSlot,
    best_host,
    budget_skips,
    eligible_host,
    host_free_slots,
    less_consumed,
    place_on_hosts,
    plan_fill,
    required_capabilities,
)
from agent_tools.chair_plan_land import (
    backoff_held,
    fetch_action,
    newest_run,
    plan_finish,
    plan_lands,
    plan_missed_closes,
)
from agent_tools.chair_plan_recover import (
    STRANDED_CAUSE,
    claimed_by,
    initiative_first_unmet_need,
    landing_initiatives,
    plan_lost_runs,
    plan_recover,
    refused_launches,
)
from agent_tools.chair_plan_review import plan_review
from agent_tools.chair_plan_routine import routine_only
from agent_tools.chair_plan_stale import plan_stale
from agent_tools.chair_plan_tune import plan_tune
from agent_tools.chair_plan_widen import plan_widen
from agent_tools.chair_rebase import plan_rebase
from agent_tools.chair_revert import revert_check
from agent_tools.chair_runnable import Blocking, TaskView, WaitingInitiative, runnable_verdict
from agent_tools.chair_schedule import Schedule, schedule_feed
from agent_tools.chair_stall_alarm import plan_stall_alarm
from agent_tools.chair_steer import steer_heads
from agent_tools.chair_types import (
    DEADLOCK_CAUSE,
    HELD_FILE_CAUSE,
    Action,
    ActionKind,
    ApprovedTask,
    DispatchFacts,
    Facts,
    HeldFile,
    IdleStallInputs,
    InitiativeFacts,
    LastCall,
    LeaseFacts,
    LimitsFacts,
    PhaseTasks,
    StallCandidate,
    action_from_store,
    action_text,
    stamp,
)
from agent_tools.ci_gate import CiGate
from agent_tools.queue_rows import launchable_by_tick
from agent_tools.route_schedule import plan_from_inputs
from core.jsontypes import is_list, is_mapping
from core.landing import DEFAULT_LAND_AT

_UNPAUSED = CiGate(False, "")
_LAUNCHES = {"relaunch", "retry", "rescue"}
_DEAD_PID_SILENCE = timedelta(minutes=10)


def _launch_cap(limits: LimitsFacts) -> int:
    return 0 if limits.get("smoke_hold") is not None else max(limits["launch_cap"], 0)


def initiative_homes(newest_run_host: Mapping[str, str], unfinished: Collection[str], local_host: str = "") -> dict[str, str]:
    """An initiative in `unfinished` (a carried partial phase or an approved task not yet landed) is homed on
    its newest run's host, "" meaning this machine; an initiative with no unfinished work has no entry.
    A run recorded under `local_host`, the chair's own name, is this machine too, so it homes on ""."""
    def here(host: str) -> str:
        return "" if local_host and host == local_host else host
    return {initiative: here(newest_run_host[initiative]) for initiative in unfinished if initiative in newest_run_host}


def _lease_gate(lease: LeaseFacts) -> list[Action] | None:
    """None when the lease is mine and the tick goes on; otherwise the one action the tick returns.
    A released, stale, expired or session-held (takeback) lease is taken; any other live holder gets standby."""
    if lease["mine"]:
        return None
    if lease["released"] or lease["stale"]:
        return [{"kind": ActionKind.TAKE_LEASE}]
    if lease.get("expired", False):
        return [{"kind": ActionKind.TAKE_LEASE, "reason": f"takeover expired at {lease.get('until', '')}"}]
    if lease.get("session_held", False):
        return [{"kind": ActionKind.TAKE_LEASE, "reason": f"takeback from {lease['holder']}"}]
    until = lease.get("until", "")
    standby: Action = {"kind": ActionKind.STANDBY, "holder": lease["holder"], "host": lease["host"]}
    if until:
        standby["until"] = until
    return [standby]


def _route_homed(
    actions: list[Action], launch_at: list[int], home: Mapping[str, str], cap: int, host_free: Sequence[HostSlot]
) -> tuple[dict[int, str], set[int], int, dict[str, int]]:
    """Route each homed relaunch, retry or rescue straight to home[initiative]: "" claims one of the cap local
    slots, a named host claims one of its free lanes by name alone, no ranking and no capability check. No
    free slot there drops the index. Returns host-by-index for the ones placed on a host, the dropped indices,
    the count of local slots this used, and the per-host lane counts consumed."""
    host_left = {name: free for name, _, _, free, _ in host_free}
    homed_at = [n for n in launch_at if action_text(actions[n], "initiative") in home]
    host_for_index: dict[int, str] = {}
    dropped: set[int] = set()
    local_used = 0
    for n in homed_at:
        destination = home[action_text(actions[n], "initiative")]
        if destination == "":
            if local_used < cap:
                local_used += 1
            else:
                dropped.add(n)
        elif host_left.get(destination, 0) > 0:
            host_left[destination] -= 1
            host_for_index[n] = destination
        else:
            dropped.add(n)
    consumed: dict[str, int] = {}
    for host in host_for_index.values():
        consumed[host] = consumed.get(host, 0) + 1
    return host_for_index, dropped, local_used, consumed


def _drained_hosts(login_hosts: Sequence[Mapping[str, object]]) -> frozenset[str]:
    """Names of rows whose state is 'draining': out of service, so a home there stays stuck past this tick,
    unlike a merely busy `active` host whose lanes will free up on their own."""
    return frozenset(str(row.get("name") or "") for row in login_hosts if row.get("state") == "draining")


def _unreachable_hosts(login_hosts: Sequence[Mapping[str, object]]) -> frozenset[str]:
    """Names of rows whose state is 'unreachable': a dead machine, so a home there is stuck."""
    return frozenset(str(row.get("name") or "") for row in login_hosts if row.get("state") == chair_login_watch.UNREACHABLE_STATE)


def _stuck_homes(actions: list[Action], launch_at: list[int], home: Mapping[str, str], facts: Facts) -> set[int]:
    """Indices whose home host is drained, unreachable, login-lapsed, failing its lane prerequisites, or whose lane is
    lost: these relocate instead of routing home. While local lanes are decompose-only, a relaunch or retry homed on
    "" is stuck too."""
    login_hosts: Sequence[Mapping[str, object]] = facts.get("login_hosts", [])
    stuck_hosts = (
        chair_login_watch.login_blocked(login_hosts)
        | _drained_hosts(login_hosts)
        | _unreachable_hosts(login_hosts)
        | lane_prereqs.gated(lane_prereqs.lane_stuck(login_hosts), _lane_gate(facts)).keys()
    )
    lost = frozenset(facts.get("lost_runs", {}))
    decompose_only = facts.get("dispatch", {}).get("local_lanes") == "decompose"
    return {
        n
        for n in launch_at
        if action_text(actions[n], "initiative") in home
        and (
            home[action_text(actions[n], "initiative")] in stuck_hosts
            or action_text(actions[n], "initiative") in lost
            or (decompose_only and home[action_text(actions[n], "initiative")] == "" and actions[n]["kind"] in ("relaunch", "retry"))
        )
    }


def _home_fetch(initiative: str, approved: list[ApprovedTask]) -> Action | None:
    """plan_lands' fetch for the initiative's newest run among its approved rows, the run its home was placed
    by; None when no row names a run, so there is nothing to fetch the move from."""
    rows = [t for t in approved if t["initiative"] == initiative and t["run"]]
    if not rows:
        return None
    run = newest_run({t["run"] for t in rows})
    return fetch_action(run, next(t["repo"] for t in rows if t["run"] == run), initiative)


def _freest_machine(
    required: frozenset[str], last: str | None, pinned: bool, local_free: int, hosts: Sequence[HostSlot]
) -> str | None:
    """The machine with the most free lanes, "" meaning this one, or None when none has a free lane.

    A host lacking `required` is not a candidate; this machine always is. A tie goes to `last`, then to this
    machine, then to the host best_host ranks first among the tied hosts. `pinned` leaves only `last`."""
    capable = [host for host in hosts if eligible_host(host, required)]
    free = {"": local_free, **{host[0]: host[3] for host in capable}}
    options = {name: lanes for name, lanes in free.items() if lanes > 0 and (not pinned or name == last)}
    if not options:
        return None
    tied = [name for name, lanes in options.items() if lanes == max(options.values())]
    if last in tied:
        return last
    if "" in tied:
        return ""
    best = best_host(required, [host for host in capable if host[0] in tied])
    return best[0] if best is not None else None


def _place_freest(
    wanting: Sequence[tuple[int, frozenset[str], str | None, bool]], local_free: int, hosts: Sequence[HostSlot]
) -> dict[int, str]:
    """Index to machine ("" this one) for each (index, required, last host, pinned) in order. Each placement
    lowers that machine's free count for the next; one with no machine free is left out."""
    if not wanting:
        return {}
    (n, required, last, pinned), *rest = wanting
    machine = _freest_machine(required, last, pinned, local_free, hosts)
    if machine is None:
        return _place_freest(rest, local_free, hosts)
    if machine == "":
        return {n: "", **_place_freest(rest, local_free - 1, hosts)}
    taken = [
        (name, weight, caps, free - 1, assigned + 1) if name == machine else (name, weight, caps, free, assigned)
        for name, weight, caps, free, assigned in hosts
    ]
    return {n: machine, **_place_freest(rest, local_free, taken)}


def _cap_launches(
    actions: list[Action], cap: int, initiatives: list[InitiativeFacts], host_free: Sequence[HostSlot], home: Mapping[str, str],
    facts: Facts,
) -> tuple[list[Action], dict[str, int]]:
    """A relaunch or retry goes to the machine with the most free lanes, this one included unless its local lanes are
    decompose-only (_place_freest): a
    tie goes to the initiative's home, then to this machine, then to the host best_host ranks first. A host
    lacking the initiative's capabilities is skipped. A placement here carries no host, one elsewhere carries
    host, and a paired clear_branches always runs locally. A move off a remote home plans a fetch of its newest
    run's branches first; with no run to fetch, the initiative stays pinned to its home. A rescue keeps the old
    rule: routed to its home (see _route_homed) or, homeless, one of the cap local slots, dropped past them.

    A relaunch or retry whose home host is drained, login-lapsed, or whose lane is lost, or a "" home while local
    lanes are decompose-only, is relocated instead:
    ranked by place_on_hosts, its own old home host excluded from the candidates, never a local lane, with a
    fetch for its newest run's branches planned right before its own first action; with no run to fetch it is
    dropped and a needs_chair names it instead. What nothing can take is dropped. A dropped relaunch takes its
    paired clear_branches with it.

    Returns the resulting actions and a mapping of host name to the lanes this placement took, for the fill
    step that follows to subtract.
    """
    launch_at = [n for n, a in enumerate(actions) if a["kind"] in _LAUNCHES]
    stuck = _stuck_homes(actions, launch_at, home, facts)
    stuck_initiatives = {action_text(actions[n], "initiative") for n in stuck}
    freest_at = [n for n in launch_at if actions[n]["kind"] in ("relaunch", "retry") and n not in stuck]
    freest_initiatives = {action_text(actions[n], "initiative") for n in freest_at}
    rescue_at = [n for n in launch_at if n not in freest_at]
    routed_home = {i: h for i, h in home.items() if i not in stuck_initiatives and i not in freest_initiatives}
    homed_host_for_index, homed_dropped, local_used, homed_consumed = _route_homed(actions, rescue_at, routed_home, cap, host_free)
    unhomed_at = [n for n in rescue_at if action_text(actions[n], "initiative") not in routed_home and n not in stuck]
    overflow = unhomed_at[max(0, cap - local_used) :]
    movable = {action_text(actions[n], "initiative") for n in stuck if actions[n]["kind"] in ("relaunch", "retry")}
    fetches = {i: _home_fetch(i, facts["approved"]) for i in movable}
    unfetchable = {i for i, fetch in fetches.items() if fetch is None}
    stuck_hostable = [n for n in stuck if action_text(actions[n], "initiative") in movable - unfetchable and actions[n]["kind"] != "rescue"]
    by_id = {i["id"]: i for i in initiatives}

    def required_for(n: int) -> frozenset[str]:
        initiative = action_text(actions[n], "initiative")
        return required_capabilities(by_id[initiative]) if initiative in by_id else frozenset()

    ordered = stuck_hostable
    rest = [(action_text(actions[n], "initiative"), required_for(n)) for n in ordered]
    excluded = {home[action_text(actions[n], "initiative")] for n in stuck if home.get(action_text(actions[n], "initiative"))}
    reduced_host_free = [
        (name, weight, capabilities, max(0, free - homed_consumed.get(name, 0)), assigned)
        for name, weight, capabilities, free, assigned in host_free
        if name not in excluded
    ]
    placed = iter(place_on_hosts(rest, reduced_host_free))
    next_placed = next(placed, None)
    host_for_index: dict[int, str] = dict(homed_host_for_index)
    for n in ordered:
        if next_placed is not None and action_text(next_placed, "initiative") == action_text(actions[n], "initiative"):
            host_for_index[n] = action_text(next_placed, "host")
            next_placed = next(placed, None)
    taken_so_far: dict[str, int] = {}
    for host in host_for_index.values():
        taken_so_far[host] = taken_so_far.get(host, 0) + 1
    # A move off a remote home needs a fetch of its branches; with none to fetch the initiative stays pinned there.
    free_fetches = {i: _home_fetch(i, facts["approved"]) for i in freest_initiatives if home.get(i)}
    # Decompose-only local lanes take no relaunch or retry: the freest machine is then always a lane host (2026-10-06,
    # chair-widens and each-release were placed on the decompose-only Mac).
    decompose_only = facts.get("dispatch", {}).get("local_lanes") == "decompose"
    local_left = 0 if decompose_only else max(0, cap - local_used - min(len(unhomed_at), max(0, cap - local_used)))
    freest = _place_freest(
        [
            (
                n,
                required_for(n),
                home.get(action_text(actions[n], "initiative")),
                bool(home.get(action_text(actions[n], "initiative"))) and free_fetches[action_text(actions[n], "initiative")] is None,
            )
            for n in freest_at
        ],
        local_left,
        less_consumed(host_free, taken_so_far),
    )
    host_for_index = {**host_for_index, **{n: machine for n, machine in freest.items() if machine}}
    consumed: dict[str, int] = {}
    for host in host_for_index.values():
        consumed[host] = consumed.get(host, 0) + 1
    dropped = (
        homed_dropped
        | {n for n in stuck if n not in host_for_index}
        | {n for n in overflow if n not in host_for_index}
        | {n for n in freest_at if n not in freest}
    )
    dropped_initiatives = {action_text(actions[n], "initiative") for n in dropped if actions[n]["kind"] == "relaunch"}
    kept_at = [
        n
        for n, a in enumerate(actions)
        if n not in dropped and not (a["kind"] == "clear_branches" and action_text(a, "initiative") in dropped_initiatives)
    ]
    moved_off_home = {
        action_text(actions[n], "initiative")
        for n, machine in freest.items()
        if home.get(action_text(actions[n], "initiative")) and machine != home[action_text(actions[n], "initiative")]
    }
    relocated = {action_text(actions[n], "initiative") for n in stuck_hostable if n in host_for_index} | moved_off_home
    # The fetch goes ahead of the moved initiative's first kept action, a mark_lost or its clear_branches.
    fetch_before = {
        min(n for n in kept_at if actions[n].get("initiative") == i): fetch
        for i, fetch in {**fetches, **free_fetches}.items()
        if i in relocated and fetch is not None
    }
    kept = [
        action
        for n in kept_at
        for action in (
            *([fetch_before[n]] if n in fetch_before else []),
            _hosted(actions[n], host_for_index.get(n), routed_home),
        )
    ]
    # A stuck home with no run to fetch from never moves blind: the chair hears why the relaunch was dropped.
    unmoved: list[Action] = [{"kind": ActionKind.NEEDS_CHAIR, "initiative": i, "cause": "home_unfetchable"} for i in sorted(unfetchable)]
    return [*kept, *unmoved], consumed


def _needs_chair_only(actions: list[Action]) -> list[Action]:
    return [a for a in actions if a["kind"] == "needs_chair"]


def _without_carried_lands(lands: list[Action], carries: list[Action]) -> list[Action]:
    """A phase planned for carry is not also landed this tick, by phase or by task."""
    carried = {(action_text(a, "initiative"), action_text(a, "phase")) for a in carries if a["kind"] == "carry_phase"}
    return [a for a in lands if not (a["kind"] in ("land_phase", "partial_land") and (action_text(a, "initiative"), action_text(a, "phase")) in carried)]


def _landing_initiatives(facts: Facts, lands: list[Action]) -> frozenset[str]:
    """Initiatives a land in flight touches (landing_initiatives), plus those with a land_phase or partial_land planned
    this tick. Another initiative in the landing repo is not withheld: it launches beside the land."""
    return landing_initiatives(facts) | frozenset(action_text(a, "initiative") for a in lands if a["kind"] in ("land_phase", "partial_land"))


def _is_launch(action: Action) -> bool:
    return action["kind"] in _LAUNCHES or action["kind"] == "launch_epic"


def _with_rebases(actions: list[Action], rebases: list[Action]) -> list[Action]:
    """Each rebase_phase directly before the first relaunch, retry, rescue or launch_epic of its initiative.

    A rebase whose launch the cap dropped has no anchor and leads the list: it starts no run, so the cap does not bind it."""
    first: dict[str, int] = {}
    for n in reversed(range(len(actions))):
        if _is_launch(actions[n]):
            first[action_text(actions[n], "initiative")] = n
    unanchored = [r for r in rebases if action_text(r, "initiative") not in first]
    placed = [x for n, a in enumerate(actions) for x in (*(r for r in rebases if first.get(action_text(r, "initiative")) == n), a)]
    return [*unanchored, *placed]


def _hosted(action: Action, placed: str | None, routed_home: Mapping[str, str]) -> Action:
    """A launch gains the host it was placed on. A clear_branches gains its initiative's home host, so its carry
    runs where the relaunch will; a local home or a relocated initiative leaves it without one."""
    if placed is not None:
        return {**action, "host": placed}
    home = routed_home.get(action.get("initiative", ""), "")
    return {**action, "host": home} if action["kind"] == "clear_branches" and home else action


def _with_carry(action: Action, approved: Sequence[ApprovedTask]) -> Action:
    """A clear_branches gains `carry`, the sorted phases of the initiative still partial, when there are any."""
    if action["kind"] != "clear_branches":
        return action
    carry = sorted(chair_plan_prune.phases_to_carry(approved, action_text(action, "initiative")))
    return {**action, "carry": carry} if carry else action


def _with_ceilings(action: Action, limits: LimitsFacts) -> Action:
    """A launch gains the verdict's tier and effort ceilings when both keys are present; `limits_facts` sets them only under go_degraded."""
    tier, effort = limits.get("tier_ceiling"), limits.get("effort_ceiling")
    if action["kind"] not in _CAPPED or tier is None or effort is None:
        return action
    return {**action, "tier_ceiling": tier, "effort_ceiling": effort}


def _dispatch_room(dispatch: DispatchFacts) -> int:
    """The lanes this machine has free before any launch this tick."""
    return max(0, dispatch["max_in_flight"] - dispatch["live_runs"])


def _free_lanes(cap: int, kept: int, dispatch: DispatchFacts, hosted_kept: int = 0) -> int:
    """The chair machine's lanes left for fill: the cap less every kept launch, local or hosted, and this machine's
    room less its local ones."""
    return max(0, min(cap - kept - hosted_kept, dispatch["max_in_flight"] - dispatch["live_runs"] - kept))


_CAPPED = _LAUNCHES | {"launch_epic", "launch_decompose"}


def _cap_count(actions: Sequence[Action]) -> int:
    return sum(a["kind"] in _CAPPED for a in actions)


def _within_cap(actions: list[Action], budget: int) -> list[Action]:
    """The first `budget` launches, relaunches, retries, rescues and decomposes, wherever they are placed; the rest
    are dropped, and a dropped relaunch takes its paired clear_branches. Every other action is kept."""
    launch_at = [n for n, a in enumerate(actions) if a["kind"] in _CAPPED]
    over = frozenset(launch_at[max(0, budget) :])
    dropped = frozenset(action_text(actions[n], "initiative") for n in over if actions[n]["kind"] == "relaunch")
    return [
        a
        for n, a in enumerate(actions)
        if n not in over and not (a["kind"] == "clear_branches" and a.get("initiative") in dropped)
    ]


def _fetch_exit_actions(facts: Facts) -> list[Action]:
    """One fetch_exit per remote-unfetched initiative, naming its stranded run and, when known, the host that ran it."""
    run_hosts = facts.get("run_hosts", {})
    return [_fetch_exit_action(initiative, run, run_hosts.get(run)) for initiative, run in facts.get("remote_unfetched", {}).items()]


def _fetch_exit_action(initiative: str, run: str, host: object) -> Action:
    """A fetch_exit carries host only when it is a non-empty name; a local run has none."""
    if isinstance(host, str) and host:
        return {"kind": ActionKind.FETCH_EXIT, "initiative": initiative, "run": run, "host": host}
    return {"kind": ActionKind.FETCH_EXIT, "initiative": initiative, "run": run}


def _withhold_remote_unfetched(actions: list[Action], remote_unfetched: frozenset[str]) -> list[Action]:
    """Drop a relaunch for a remote-unfetched initiative; a dropped relaunch takes its paired clear_branches with it."""
    dropped = {n for n, a in enumerate(actions) if a["kind"] == "relaunch" and action_text(a, "initiative") in remote_unfetched}
    return [
        a
        for n, a in enumerate(actions)
        if n not in dropped and not (a["kind"] == "clear_branches" and action_text(a, "initiative") in remote_unfetched)
    ]


_HOST_BOUND_KINDS = frozenset({"fetch", "clear_branches", "land", "land_phase", "partial_land"})


def _withhold_blocked_hosts(actions: list[Action], facts: Facts) -> list[Action]:
    """Drop a fetch, clear_branches or land whose run or initiative is homed on a login-blocked host.

    The run is looked up in run_hosts first, then the initiative in initiative_homes. needs_chair and every other
    kind pass; the filter reads only these facts, so a host whose login_ok turns true plans again that same tick.
    """
    blocked = chair_login_watch.login_blocked(facts.get("login_hosts", []))
    run_hosts = facts.get("run_hosts", {})
    homes = facts.get("initiative_homes", {})
    return [
        a
        for a in actions
        if not (
            blocked
            and a["kind"] in _HOST_BOUND_KINDS
            and (run_hosts.get(a.get("run", "")) or homes.get(a.get("initiative", ""))) in blocked
        )
    ]


def _withhold_not_exited(actions: list[Action], not_exited: frozenset[str]) -> list[Action]:
    """Drop a relaunch for an initiative whose newest run has no recorded exit; its paired clear_branches goes with it.

    A stale-looking lease is never enough on its own; only facts run_exited being true clears this gate.
    """
    dropped = {n for n, a in enumerate(actions) if a["kind"] == "relaunch" and action_text(a, "initiative") in not_exited}
    return [
        a
        for n, a in enumerate(actions)
        if n not in dropped and not (a["kind"] == "clear_branches" and action_text(a, "initiative") in not_exited)
    ]


def _withhold_lost_runs(actions: list[Action], lost: frozenset[str]) -> list[Action]:
    """Drop a lost-run initiative's ordinary relaunch, retry and rescue: plan_lost_runs fully covers its recovery this tick.

    A dropped relaunch takes its paired clear_branches with it. needs_chair is untouched: a quarantine on an
    unrelated task of the same initiative still yields its own report as today.
    """
    dropped = {
        n
        for n, a in enumerate(actions)
        if action_text(a, "initiative") in lost and (a["kind"] == "relaunch" or a["kind"] in {"retry", "rescue"})
    }
    return [
        a
        for n, a in enumerate(actions)
        if n not in dropped and not (a["kind"] == "clear_branches" and action_text(a, "initiative") in lost)
    ]


def _live_running_ids(facts: Facts) -> frozenset[str]:
    """Initiatives (and `initiative.phase` keys) whose entries in `facts['running']` represent a live runner."""
    ids: set[str] = set()
    for r in facts.get("running", []):
        if not (r.get("live", True) and r.get("state", "running") == "running"):
            continue
        phase = r.get("phase")
        ids.add(f"{r['id']}.{phase}" if phase else r["id"])
    return frozenset(ids)


def _holder_is_live(holder_run: str, live_ids: frozenset[str]) -> bool:
    """True when `holder_run` (e.g. `x-1`, `x.p1-1`, or a bare test id) names a live entry in `live_ids`."""
    return holder_run in live_ids or re.sub(r"-\d+$", "", holder_run) in live_ids


def _lease_held_ids(facts: Facts) -> frozenset[str]:
    """Initiatives whose launch was refused on a lease whose holder is still running. A gone holder waits for nothing.

    A live holder past the TTL since the last refusal is also past it since the first, so that case is the stuck one and stays held."""
    running = _live_running_ids(facts)
    return frozenset(i for i, s in facts.get("lease_refusals", {}).items() if _holder_is_live(s["holder_run"], running))


def _lease_stuck_actions(facts: Facts, now: datetime | None) -> list[Action]:
    """One lease_stuck needs_chair per initiative whose live holder has refused it for the TTL, unless its key is reported.

    The key `lease_stuck|<initiative>|<holder_run>` shares the relaunch_loop_reported set."""
    reported = set(facts.get("relaunch_loop_reported", []))
    running = _live_running_ids(facts)
    due = [
        (initiative, streak)
        for initiative, streak in facts.get("lease_refusals", {}).items()
        if (first := _parse_utc(streak["first_at"])) is not None
        and now is not None
        and chair_lease_refusal.stuck_due(first, now, _holder_is_live(streak["holder_run"], running))
        and f"lease_stuck|{initiative}|{streak['holder_run']}" not in reported
    ]
    return [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "initiative": initiative,
            "cause": "lease_stuck",
            "reason": f"run {s['holder_run']} still holds the lease; launches refused from {s['first_at']} to {s['last_at']}",
        }
        for initiative, s in due
    ]


def _withhold_lease_held(actions: list[Action], held: frozenset[str]) -> list[Action]:
    """Drop a lease-held initiative's relaunch, retry and rescue, and the paired clear_branches. needs_chair is untouched."""
    return [
        a
        for a in actions
        if not (action_text(a, "initiative") in held and a["kind"] in ("relaunch", "retry", "rescue", "clear_branches"))
    ]


def _unmet_needs_ids(initiatives: list[InitiativeFacts]) -> frozenset[str]:
    """Initiatives no launch_epic may take this tick: no ready task has every need landed."""
    return frozenset(i["id"] for i in initiatives if initiative_first_unmet_need(i) is not None)


def _steer_deferred(action: Action) -> bool:
    """A needs_chair raised once a steer pair's streak reached the ceiling."""
    return action["kind"] == "needs_chair" and action.get("cause") == "steer_deferred"


def _unstarted_waiting_chair(initiatives: list[InitiativeFacts]) -> list[Action]:
    """waiting-on reports for unstarted initiatives only; plan_recover's own waiting-on reports cover the
    started ones, so this never double-reports."""
    return [
        {"kind": ActionKind.NEEDS_CHAIR, "initiative": i["id"], "cause": f"waiting on {need}"}
        for i in initiatives
        if not i["started"] and (need := initiative_first_unmet_need(i)) is not None
    ]


def _lane_gate(facts: Facts) -> bool:
    """Whether the lane-host prerequisite gate is on: the dispatch's `lane_prereqs`, on when absent."""
    return facts.get("dispatch", {}).get("lane_prereqs", True) is not False


def _login_needs_chair_actions(facts: Facts, now: datetime | None) -> list[Action]:
    """Login-lapsed, host-unreachable and lane-prerequisite notices; host_back needs the tick's clock and is absent
    without it."""
    login_hosts = facts.get("login_hosts", [])
    back = chair_login_watch.host_back_needs_chair(login_hosts, now.isoformat()) if now is not None else []
    return [
        *chair_login_watch.login_needs_chair(login_hosts),
        *chair_login_watch.host_unreachable_needs_chair(login_hosts),
        *(lane_prereqs.lane_needs_chair(login_hosts) if _lane_gate(facts) else []),
        *back,
    ]


def _held_reason(held: HeldFile) -> str:
    """The action's reason: the diff summary when the row has one, else the export's own reason text."""
    summary = held.get("diff_summary")
    what = f"changed with no matching store change ({summary})" if summary else held["reason"]
    return f"{held['path']}: {what}; keep it with `cox route import`, or restore the export"


def plan_held_files(facts: Facts) -> list[Action]:
    """One needs_chair per file the last board export held, naming its path, unless the same held text (`path|blob`)
    was already reported: a hand edit reaches the chair once, never silently, and a new edit to the file again."""
    reported = set(facts.get("held_reported", []))
    return [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "initiative": held["initiative"],
            "cause": HELD_FILE_CAUSE,
            "path": held["path"],
            "blob": held["blob"],
            "reason": _held_reason(held),
        }
        for held in facts.get("held_files", [])
        if f"{held['path']}|{held['blob']}" not in reported
    ]


def plan_close_initiatives(facts: Facts) -> list[Action]:
    """One close_initiative per todo initiative with task rows that are all done or dropped; state is done when any task is done."""
    return [
        {"kind": ActionKind.CLOSE_INITIATIVE, "initiative": entry["id"], "state": "done" if "done" in entry["task_states"] else "dropped"}
        for entry in facts.get("todo_initiatives", [])
        if entry["task_states"] and set(entry["task_states"]) <= {"done", "dropped"}
    ]


def _empty_decompose_needs_chair_actions(facts: Facts) -> list[Action]:
    """One needs_chair per empty_decompose entry not yet reported for its `<initiative>|<run>`. It only reports; the remedy is the requeue argv."""
    # `<initiative>|<run>` of each empty_decompose needs_chair already in the action log; absent means none. Not yet declared
    # on Facts, like login_hosts: the facts task fills it from chair_actions and then declares it.
    reported = set(facts.get("empty_decompose_reported", []))
    return [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "initiative": entry["initiative"],
            "run": entry["run"],
            "cause": "empty_decompose",
            "reason": entry.get("refusal") or f"refusal line not found in the decompose log for {entry['run']}",
            "remedy": "requeue",
            "command": ["cox", "route", "requeue", entry["initiative"]],
        }
        for entry in facts.get("empty_decompose", [])
        if f"{entry['initiative']}|{entry['run']}" not in reported
    ]


def _decompose_gate(facts: Facts) -> tuple[frozenset[str], list[Action]]:
    """Intake paths whose decompose is at the empty-run limit, and one needs_chair for each not yet reported.

    The initiative is the newest run id without its `-<n>` suffix, as `chair_facts.run_initiative` takes it;
    chair_facts imports this module, so the pattern is repeated here rather than imported."""
    streaks = facts.get("decompose_streaks", {})
    reported = set(facts.get("decompose_stalled_reported", []))
    keyed = [
        (path, s, re.sub(r"-\d+$", "", s.run_ids[-1]), s.run_ids[-1]) for path, s in streaks.items() if s.run_ids
    ]
    actions: list[Action] = [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "initiative": initiative,
            "run": run,
            "cause": "decompose_stalled",
            "reason": stalled_reason(path, s),  # an empty run, or one whose tasks collided (C5)
        }
        for path, s, initiative, run in keyed
        if f"{initiative}|{run}" not in reported
    ]
    return frozenset(streaks), actions




def _queued_after_rows_needs_chair(facts: Facts) -> list[Action]:
    """One needs_chair per intake whose decompose run wrote task items while the intake row stayed queued, told once per
    `<intake>|<run>`. The in-flight gate holds such an intake for good, so a person must say whether its rows stand;
    nothing here marks the intake."""
    reported = set(facts.get("decompose_queued_after_rows_reported", []))
    return [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "intake": path,
            "run": run,
            "cause": QUEUED_AFTER_ROWS_CAUSE,
            "reason": (f"decompose run {run} of {path} wrote task items, but the intake row is still queued, so no "
                       "decompose of it launches again; check its rows, then requeue the intake or mark it decomposed"),
        }
        for path, run in sorted(facts.get("decompose_queued_after_rows", {}).items())
        if f"{path}|{run}" not in reported
    ]


def _bad_repo_needs_chair(facts: Facts) -> list[Action]:
    """One needs_chair per intake whose recorded repo is unusable and not yet reported; the reason names the repo."""
    reported = set(facts.get("decompose_bad_repo_reported", []))
    return [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "intake": path,
            "cause": BAD_REPO_CAUSE,
            "reason": f"decompose of {path} skipped: {reason}",
        }
        for path, reason in sorted(facts.get("decompose_bad_repo", {}).items())
        if path not in reported
    ]


# The tick length the miss backoff counts in: chair_run.DEFAULT_INTERVAL, the service's default. A longer real interval
# only makes the backoff shorter in ticks; it never makes a skipped intake launch more often than once per window.
MISS_TICK_SECONDS = 60
MISSING_IDEA_CAUSE = "decompose_missing_idea"  # chair_facts.MISSING_IDEA_CAUSE: chair_facts imports this module


def _miss_skipped(miss: DecomposeMiss, current: str, now: datetime | None) -> bool:
    """`is_skipped` at the tick's clock. With no clock, or a recorded time that does not parse, an unchanged intake is
    skipped: holding one intake back a tick costs less than letting a broken launch take every tick's slot."""
    if current != miss.fingerprint:
        return False
    try:
        return True if now is None else is_skipped(miss, current, now.isoformat(), MISS_TICK_SECONDS)
    except ValueError:
        return True


def _decompose_miss_gate(facts: Facts, now: datetime | None) -> tuple[frozenset[str], list[Action]]:
    """Intake paths whose decompose found no idea file and are still backing off, and one needs_chair for each that has
    missed MISS_ESCALATE_AT times on an unchanged intake and was not yet reported for that fingerprint.

    A path with no current fingerprint is never skipped: nothing can say the intake is unchanged."""
    current = facts.get("decompose_miss_fingerprints", {})
    reported = set(facts.get("decompose_misses_reported", []))
    unchanged = {
        path: miss
        for path, miss in facts.get("decompose_misses", {}).items()
        if path in current and current[path] == miss.fingerprint
    }
    skipped = frozenset(path for path, miss in unchanged.items() if _miss_skipped(miss, current[path], now))
    actions: list[Action] = [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "initiative": miss.intake_id,
            "cause": MISSING_IDEA_CAUSE,
            "reason": escalation_reason(miss),
            "intake": path,
            "fingerprint": miss.fingerprint,
        }
        for path, miss in sorted(unchanged.items())
        if needs_escalation(miss, f"{path}|{miss.fingerprint}" in reported)
    ]
    return skipped, actions


def _login_check_actions(facts: Facts, now: datetime | None) -> list[Action]:
    """One check_login per due host; requires the tick's clock, like housekeeping."""
    if now is None:
        return []
    login_hosts = facts.get("login_hosts", [])
    return [{"kind": ActionKind.CHECK_LOGIN, "host": name} for name in chair_login_watch.due_for_login_check(login_hosts, now.isoformat())]


def _probe_host_actions(facts: Facts, now: datetime | None) -> list[Action]:
    """One probe_host per unreachable host due for a probe; requires the tick's clock."""
    if now is None:
        return []
    login_hosts = facts.get("login_hosts", [])
    return [{"kind": ActionKind.PROBE_HOST, "host": name} for name in chair_login_watch.due_for_probe(login_hosts, now.isoformat())]


def _stall_reason(last_call: LastCall | None, idle: float) -> str:
    minutes = round(idle)
    called = f"{last_call['role']} {last_call['task']}" if last_call is not None else "no node call yet"
    return f"{called}, idle {minutes}m"


def _stall_needs_chair(candidate: StallCandidate, idle: float) -> Action:
    return {
        "kind": ActionKind.NEEDS_CHAIR,
        "initiative": candidate["initiative"],
        "run": candidate["run"],
        "cause": "stalled",
        "reason": _stall_reason(candidate["last_call"], idle),
    }


def plan_stall(candidates: list[StallCandidate], now: datetime) -> list[Action]:
    """stalled_usr1 for a local run's first stall, stalled_stop plus needs_chair for its second, needs_chair alone for a remote run."""
    actions: list[Action] = []
    for candidate in candidates:
        last_call = candidate["last_call"]
        idle = chair_stall.idle_minutes(last_call["ts"] if last_call is not None else None, candidate["started_at"], now)
        started = chair_stall.started_minutes(candidate["started_at"], now)
        if not chair_stall.is_stalled(idle, started):
            continue
        if not candidate["local"]:
            actions.append(_stall_needs_chair(candidate, idle))
        elif not candidate["usr1_sent"]:
            actions.append({"kind": ActionKind.STALLED_USR1, "run": candidate["run"], "initiative": candidate["initiative"]})
        else:
            actions.append({"kind": ActionKind.STALLED_STOP, "run": candidate["run"], "initiative": candidate["initiative"]})
            actions.append(_stall_needs_chair(candidate, idle))
    return actions


def plan_idle_stall(inputs: IdleStallInputs | None, now: datetime) -> list[Action]:
    """One needs_chair for a stall whose diagnosis signature is not already the open item's."""
    if inputs is None or not is_stalled(inputs, now):
        return []
    diagnosis = diagnose(inputs)
    if inputs["open_signature"] == diagnosis["signature"]:
        return []
    return [
        {
            "kind": ActionKind.NEEDS_CHAIR,
            "initiative": diagnosis["subject"],
            "cause": "idle_stall",
            "reason": diagnosis["text"],
            "signature": diagnosis["signature"],
        }
    ]


def deferred_land_deadlock(facts: Facts, now: datetime | None) -> tuple[str, ApprovedTask] | None:
    """Always None: no phase's land is deferred any more (a ticket phase lands once merge-ready), so no need waits on one.

    Callers stay until a later task retires the deferred action kind and this line with it."""
    return None


def _land_command(task: ApprovedTask) -> list[str] | None:
    from agent_tools.chair_exec import argv_for  # deferred: chair_exec imports chair_facts, which imports this module

    return argv_for({"kind": ActionKind.LAND, "run": task["run"], "task_id": task["id"], "repo": task["repo"]})


def plan_deferred_land_deadlock(facts: Facts, now: datetime | None) -> list[Action]:
    """One needs_chair naming a task that waits on an approved task whose land `land_at` defers; none while its signature is open."""
    found = deferred_land_deadlock(facts, now)
    if found is None:
        return []
    waiting, need = found
    signature = f"deferred_land:{waiting}"
    if facts["idle_stall"]["open_signature"] == signature:
        return []
    command = _land_command(need)
    action: Action = {
        "kind": ActionKind.NEEDS_CHAIR,
        "initiative": need["initiative"],
        "cause": DEADLOCK_CAUSE,
        "reason": f"{waiting} needs approved {need['id']}; land_at defers that land",
        "signature": signature,
    }
    if command:
        action["command"] = command
    return [action]


def _without_deadlocked(actions: list[Action], deadlock: tuple[str, ApprovedTask] | None) -> list[Action]:
    """`actions` less what the deadlock line replaces: the waiting action and the `waiting on <need>` needs_chair of its initiative."""
    if deadlock is None:
        return actions
    initiative = deadlock[1]["initiative"]
    return [
        a for a in actions
        if not (
            a.get("initiative") == initiative
            and (a["kind"] == "waiting" or (a["kind"] == "needs_chair" and str(a.get("cause", "")).startswith("waiting on ")))
        )
    ]


def reported_waiting(facts: Facts, now: datetime | None) -> list[WaitingInitiative]:
    """`waiting_initiatives` less the initiative a deadlock line names, for the status line's `waiting:` parts."""
    deadlock = deferred_land_deadlock(facts, now)
    return [w for w in waiting_initiatives(facts) if deadlock is None or w.initiative != deadlock[1]["initiative"]]


def _silent_dead_pid(entry: object, now: datetime) -> bool:
    """alive is False and an aware last_beat_at at least _DEAD_PID_SILENCE before now."""
    if not is_mapping(entry) or entry.get("alive") is not False:
        return False
    beat_at = entry.get("last_beat_at")
    beat = _parse_utc(beat_at) if isinstance(beat_at, str) else None
    return beat is not None and now - beat >= _DEAD_PID_SILENCE


def _dead_pid_lost(facts: Facts, now: datetime) -> dict[str, str]:
    """Initiative to its live remote run id, for a known initiative whose probe is silently dead.

    An unfetched initiative is skipped: a cleanly finished remote run also has a dead pid, and only the fetch_exit
    planned for it this tick can show whether it exited. The next tick judges it with run_exited fetched.
    """
    raw_probes: object = facts.get("pid_probe", {})  # a malformed probe fact plans as if unprobed
    probes: Mapping[str, object] = raw_probes if is_mapping(raw_probes) else {}
    known = {i["id"] for i in facts["initiatives"]}
    unfetched = facts.get("remote_unfetched", {})
    exited = facts.get("run_exited", {})
    remote_runs: dict[str, set[str]] = {}
    for c in facts.get("stall_candidates", []):
        if not c["local"] and c["run"]:
            remote_runs.setdefault(c["initiative"], set()).add(c["run"])
    return {
        initiative: newest_run(remote_runs[initiative])
        for initiative, entry in probes.items()
        if initiative in known
        and initiative in remote_runs
        and initiative not in unfetched
        and exited.get(initiative) is not True
        and _silent_dead_pid(entry, now)
    }


def _with_dead_pid_lost(facts: Facts, now: datetime | None) -> Facts:
    """facts with silent dead-pid initiatives merged into lost_runs; a lost_runs entry keeps its own run id."""
    if now is None:
        return facts
    return {**facts, "lost_runs": {**_dead_pid_lost(facts, now), **facts.get("lost_runs", {})}}


@dataclass(frozen=True)
class TickPlan:
    actions: list[Action]
    held_for_ci: tuple[str, ...]  # started initiatives waiting only on a land, left unrelaunched while the CI gate is paused


def _land_only_ids(initiatives: list[InitiativeFacts], approved: list[ApprovedTask]) -> frozenset[str]:
    """Started initiatives with no launchable ready task whose every unmet need is an approved task not yet landed."""
    pending = {(a["initiative"], a["id"]) for a in approved}

    def unmet(i: InitiativeFacts) -> set[str]:
        return {n for t in [*i["ready_tasks"], *i.get("waiting_tasks", [])] for n in t["needs"] if n not in i["landed"]}

    return frozenset(
        i["id"]
        for i in initiatives
        if i["started"] and initiative_first_unmet_need(i) is not None and all((i["id"], n) in pending for n in unmet(i))
    )


def _hold_for_ci(actions: list[Action], held: frozenset[str]) -> list[Action]:
    """Drop each held initiative's relaunch and its paired clear_branches; every other action stays."""
    return [a for a in actions if not (a["kind"] in {"relaunch", "clear_branches"} and a.get("initiative") in held)]


def _gated_initiatives(facts: Facts) -> frozenset[str]:
    """Initiatives the chair neither launches, relaunches nor lands: held ones, and ones deferred to a later release."""
    return frozenset(facts.get("held_initiatives", [])) | frozenset(facts.get("deferred_initiatives", {}))


def _without_gated_launches(actions: list[Action], gated: frozenset[str]) -> list[Action]:
    """Drop each gated initiative's launch-kind actions and its clear_branches; needs_chair and mark_lost stay."""
    return [a for a in actions if not ((a["kind"] in _LAUNCHES or a["kind"] == "clear_branches") and a.get("initiative") in gated)]


def _without_gated_lands(lands: list[Action], gated: frozenset[str]) -> list[Action]:
    """Drop a gated initiative's land_phase and partial_land; a fetch, a needs_chair report and an action with no initiative stay."""
    return [a for a in lands if not (a["kind"] in ("land_phase", "partial_land") and a.get("initiative") in gated)]


def _without_widened(actions: list[Action], widened: frozenset[tuple[str, str]]) -> list[Action]:
    """Drop the needs_chair, retry and rescue of a task that gets a widen_ticket; an action with no task_id stays."""
    return [
        a
        for a in actions
        if not (a["kind"] in {"needs_chair", "retry", "rescue"} and (a.get("initiative"), a.get("task_id")) in widened)
    ]


def _task_views(initiative: InitiativeFacts, rows: Sequence[PhaseTasks]) -> tuple[tuple[TaskView, ...], tuple[str, ...]]:
    """The initiative's tasks for `runnable_verdict`, and the sorted phases they span.

    A ready row task with no ready_tasks or waiting_tasks entry is claimed or held, so it is passed as `claimed`.
    A `merged` row state passes through to the view unchanged."""
    entries = {t["id"]: t for t in [*initiative.get("waiting_tasks", []), *initiative["ready_tasks"]]}
    in_rows = {task_id for row in rows for task_id, _ in row["tasks"]}
    from_rows = tuple(
        TaskView(
            task_id,
            row["phase"],
            "claimed" if state == "ready" and task_id not in entries else state,
            tuple(entries[task_id]["needs"]) if state == "ready" and task_id in entries else (),
        )
        for row in rows
        for task_id, state in row["tasks"]
    )
    queued = tuple(
        TaskView(t["id"], t.get("phase", ""), "ready", tuple(t["needs"])) for t in entries.values() if t["id"] not in in_rows
    )
    done = tuple(TaskView(task_id, "", "done") for task_id in sorted(initiative["landed"]) if task_id not in in_rows)
    phases = tuple(sorted({*(row["phase"] for row in rows), *(t.phase for t in queued)}))
    return (*from_rows, *queued, *done), phases


def waiting_initiatives(facts: Facts) -> list[WaitingInitiative]:
    """Initiatives with a phase_tasks row and no runnable task, by initiative id; one with no row is never blocked."""
    rows = facts.get("phase_tasks", [])
    verdicts = [
        (initiative["id"], runnable_verdict(*_task_views(initiative, mine), land_at=initiative.get("land_at", DEFAULT_LAND_AT)))
        for initiative in facts["initiatives"]
        for mine in [[row for row in rows if row["initiative"] == initiative["id"]]]
        if mine
    ]
    return [WaitingInitiative(initiative, verdict) for initiative, verdict in sorted(verdicts, key=lambda v: v[0]) if isinstance(verdict, Blocking)]


def _waiting_actions(waiting: Sequence[WaitingInitiative], reported: Mapping[str, str]) -> list[Action]:
    """One waiting action per initiative whose `<phase>|<quarantined>|<awaiting_land>` differs from what was last reported."""
    return [
        {
            "kind": ActionKind.WAITING,
            "initiative": w.initiative,
            "phase": w.blocking.phase,
            "quarantined": w.blocking.quarantined,
            "awaiting_land": w.blocking.awaiting_land,
        }
        for w in waiting
        if f"{w.blocking.phase}|{w.blocking.quarantined}|{w.blocking.awaiting_land}" != reported.get(w.initiative)
    ]


def _no_host(free_lanes: int, host_free: Sequence[HostSlot], consumed: Mapping[str, int], filled: Sequence[Action], reserved: bool) -> bool:
    """True when no local lane and no lane-host slot is left for an epic after recovery and fill placed theirs.

    reserved is dispatch local_lanes "decompose": the local lanes then take no epic."""
    local_epics = sum(a["kind"] == "launch_epic" and "host" not in a for a in filled)
    taken = Counter(a["host"] for a in filled if a["kind"] == "launch_epic" and "host" in a)
    host_slots = [free - taken[name] for name, *_, free, _ in less_consumed(list(host_free), dict(consumed))]
    return (reserved or free_lanes - local_epics <= 0) and not any(slot > 0 for slot in host_slots)


def _left_out_why(
    head: str, by_id: Mapping[str, InitiativeFacts], withheld_by: Mapping[str, frozenset[str]], skips: Mapping[str, str]
) -> str | None:
    """Why the launch list leaves a head out, where the facts show it; None when they show nothing."""
    named = next((why for why, ids in withheld_by.items() if head in ids), None)
    initiative = by_id.get(head)
    if named is not None:
        return named
    if head in skips:
        return f"launch budget: {skips[head]}"
    if initiative is None:
        return "not on the board"
    if initiative.get("dag_problem"):
        return "invalid dag"
    return None if initiative["ready_tasks"] else "no ready tasks"


def _stuck_steer_heads(
    heads: Sequence[str],
    launched: Collection[str],
    running: Collection[str],
    by_id: Mapping[str, InitiativeFacts],
    withheld_by: Mapping[str, frozenset[str]],
    skips: Mapping[str, str],
    no_host: bool,
) -> list[Action]:
    """One steer_head_stuck needs_chair per chain head that neither runs nor launches this tick.

    A withhold the facts show is named first: the head would not launch with lanes free. Else no host, else the
    head was left out of the launch list for a reason the facts do not show."""
    def reason(head: str) -> str:
        why = _left_out_why(head, by_id, withheld_by, skips)
        if why is not None:
            return f"launch refused: {why}"
        return "no host" if no_host else "launch refused: left out of the launch list"

    return [
        {"kind": ActionKind.NEEDS_CHAIR, "initiative": h, "cause": "steer_head_stuck", "reason": reason(h)}
        for h in heads
        if h not in running and h not in launched
    ]


_SCHEDULED_LATER = "the schedule placed it later"


def _placement_hints(facts: Facts, schedule: Schedule | None) -> dict[str, chair_launch_why.Placement]:
    """Per initiative the schedule places: host of its first this-tick launch, else scheduled_later.

    host is "" when that host is local in schedule_inputs. An Explanation names neither the node a placement waits
    behind nor a file, so a later placement always reads as the fallback text."""
    if schedule is None:
        return {}
    local = frozenset(h["name"] for h in facts.get("schedule_inputs", {}).get("hosts", []) if h["local"])
    first_host = {p.key[0]: p.host for p in reversed(schedule.launches)}  # reversed, so the first placement wins
    later = frozenset(p.key[0] for lane in schedule.lanes for p in lane.next) - first_host.keys()
    return {
        **{i: {"scheduled_later": _SCHEDULED_LATER} for i in later},
        **{i: {"host": "" if h in local else h} for i, h in first_host.items()},
    }


_PHASE_WAITS = "waits for a phase worker"
_LIVE_PHASE_STATES = ("ready", "waiting", "claimed")


def phase_row_reason(rows: Sequence[Mapping[str, str]]) -> str:
    """Why a phase-model initiative is not launched by the tick, from its open phase rows (`phase_rows` facts).

    A ready, waiting or claimed row means a phase worker will move it, so the initiative waits. With none live, the first
    failed row names its phase and finish time and hands the decision to the operator; else a quarantined one is named.
    No rows reads as waiting: absent `phase_rows` means no open phase or a queue the tick could not read, and the
    initiative then reads as it did before the rows were consulted."""
    live = any(r["state"] in _LIVE_PHASE_STATES for r in rows)
    failed = next((r for r in rows if r["state"] == "failed"), None)
    quarantined = next((r for r in rows if r["state"] == "quarantined"), None)
    if live:
        return _PHASE_WAITS
    if failed is not None:
        return f"phase {failed['phase']} finished failed {failed['finished_at']}: the operator decides (cox worker reopen)"
    if quarantined is not None:
        return f"phase {quarantined['phase']} quarantined"
    return _PHASE_WAITS


def _phase_withheld(initiatives: Sequence[InitiativeFacts]) -> dict[str, frozenset[str]]:
    """Reason to the ids of the phase-model initiatives it names, one entry per distinct `phase_row_reason`."""
    reasons = {i["id"]: phase_row_reason(i.get("phase_rows", [])) for i in initiatives if not launchable_by_tick(i)}
    return {why: frozenset(id for id, w in reasons.items() if w == why) for why in dict.fromkeys(reasons.values())}


def _unlaunched_actions(
    facts: Facts,
    launches: Sequence[Action],
    withheld_by: Mapping[str, Collection[str]],
    skips: Mapping[str, str],
    free_lanes: int,
    no_host: bool,
    pace_cap: int,
    now: datetime | None,
    stuck: Sequence[Action],
    schedule: Schedule | None = None,
) -> list[Action]:
    """One unlaunched action per ready initiative the launch list leaves out, except those with a steer_head_stuck line.

    Empty without now, as for stale and tune. Each initiative is asked on its own, so its clearing time reads from its
    own launch_history entry. host is the schedule's first placement of the initiative, "" for the chair machine, and
    absent when there is no schedule or it does not place the initiative; scheduled_later marks one it places later."""
    if now is None:
        return []
    launched = frozenset(action_text(a, "initiative") for a in launches if _is_launch(a))
    holds = [a for a in launches if a["kind"] == "steer_clear" or _steer_deferred(a)]
    reported = frozenset(action_text(a, "initiative") for a in stuck)
    history = facts.get("launch_history", {})
    hints = _placement_hints(facts, schedule)
    return [
        action
        for i in facts["initiatives"]
        if i["id"] not in reported
        for action in chair_launch_why.unlaunched(
            [{**i, **hints.get(i["id"], {})}],
            launched,
            withheld_by,
            skips,
            holds,
            free_lanes,
            no_host,
            facts["dispatch"].get("local_lanes") == "decompose",
            pace_cap,
            now,
            history.get(i["id"], {}).get("launches", []),
        )
    ]


def _planned_schedule(facts: Facts, now: datetime | None, withheld: frozenset[str] = frozenset()) -> Schedule | None:
    """The queue's Schedule, or None when the facts carry no inputs or there is no clock; withheld ids claim no surfaces."""
    if "schedule_inputs" not in facts or now is None:
        return None
    return plan_from_inputs(facts["schedule_inputs"], now, withheld)[0]


def _without_advice_clock(body: Mapping[str, object]) -> dict[str, object]:
    """A schedule body with the `at` stamp dropped from its advice: it moves every tick and says nothing new."""
    advice = body.get("advice", [])
    rows = advice if is_list(advice) else []
    return {**body, "advice": [{k: v for k, v in a.items() if k != "at"} for a in rows if is_mapping(a)]}


def _schedule_update(facts: Facts, schedule: Schedule | None, now: datetime | None) -> list[Action]:
    """One schedule_updated action when the feed form differs from the previous tick's, else none."""
    if schedule is None or now is None:
        return []
    feed = schedule_feed(schedule, now)
    previous = facts.get("previous_schedule_feed")
    old_body: object = {} if previous is None else previous.get("schedule", {})
    new_body = feed["schedule"]
    unchanged = (
        previous is not None and is_mapping(old_body) and is_mapping(new_body) and _without_advice_clock(old_body) == _without_advice_clock(new_body)
    )
    return [] if unchanged else [action_from_store(feed["action"])]


# C1 (event-driven chair): the holder's plan is split by kind of work, so each kind can later run as its own queue
# worker. Each kind's planner is pure: the tick's basis (the facts and the gates more than one kind reads) and the
# plans of the kinds it depends on, in; that kind's actions, in named slots, out. `_plan_as_holder` runs them in
# dependency order and lays the slots out in the tick's order, which is the one the actions have always had.


@dataclass(frozen=True)
class TickBasis:
    """The facts a holder's tick plans from, and the gates more than one kind reads. Every field but `facts` is a
    frozenset, a tuple or a frozen record; no planner writes to `facts` (test_chair_plan_kinds checks it)."""

    facts: Facts  # the raw facts with silent dead-pid runs lost and a steer cycle's non-live holders dropped
    now: datetime | None
    held: frozenset[str]  # started initiatives the paused CI gate holds from a relaunch
    schedule: Schedule | None
    gated: frozenset[str]  # held, or deferred to a later release
    lost: frozenset[str]
    remote_unfetched: frozenset[str]
    deadlock: tuple[str, ApprovedTask] | None
    waiting: tuple[WaitingInitiative, ...]
    waiting_ids: frozenset[str]
    lease_held: frozenset[str]


def tick_basis(raw_facts: Facts, now: datetime | None, held: frozenset[str] = frozenset()) -> TickBasis:
    facts = chair_steer_cycle.break_cycle(_with_dead_pid_lost(raw_facts, now))[0]
    waiting = tuple(waiting_initiatives(facts))
    return TickBasis(
        facts=facts,
        now=now,
        held=held,
        schedule=_planned_schedule(facts, now),
        gated=_gated_initiatives(facts),
        lost=frozenset(facts.get("lost_runs", {})),
        remote_unfetched=frozenset(facts.get("remote_unfetched", {})),
        deadlock=deferred_land_deadlock(facts, now),
        waiting=waiting,
        waiting_ids=frozenset(w.initiative for w in waiting),
        lease_held=_lease_held_ids(facts),
    )


@dataclass(frozen=True)
class WatchPlan:
    reverts: list[Action]  # a revert starts no run, so a red main is healed under the hard stop too


def plan_watch_kind(basis: TickBasis) -> WatchPlan:
    """A landed commit whose main CI went red is reverted."""
    return WatchPlan(reverts=revert_check(basis.facts.get("landed_main", [])))


@dataclass(frozen=True)
class LandPlan:
    lands: list[Action]
    fetch_exits: list[Action]
    deadlock_chair: list[Action]
    carries: list[Action]
    closes: list[Action]


def plan_land_kind(basis: TickBasis) -> LandPlan:
    """Phases to land, exited remote runs to fetch, stranded phases to carry, and initiatives to close."""
    facts = basis.facts
    carries = plan_carry(facts.get("stranded", []))
    return LandPlan(
        lands=_without_carried_lands(_without_gated_lands(plan_lands(facts, basis.now), basis.gated), carries),
        fetch_exits=_fetch_exit_actions(facts),
        deadlock_chair=plan_deferred_land_deadlock(facts, basis.now),
        carries=carries,
        closes=[*plan_close_initiatives(facts), *plan_finish(facts), *plan_missed_closes(facts)],
    )


@dataclass(frozen=True)
class DecomposePlan:
    empty_needs_chair: list[Action]
    stalled_needs_chair: list[Action]
    # A skipped intake stays in facts["intake"] (so no pull is planned), but plan_fill never launches it.
    stalled_intake: frozenset[str]
    # An intake whose decompose is still in flight, on any machine: it stays queued, but no second one launches.
    in_flight_intake: frozenset[str] = frozenset()


def plan_decompose_kind(basis: TickBasis) -> DecomposePlan:
    """Empty decomposes and stalled or missed intakes are reported to the chair; the stalled ones launch nothing, nor
    does an intake whose decompose is still in flight (`facts["decompose_in_flight"]`), whichever worker reads it."""
    streak_stalled, streak_needs_chair = _decompose_gate(basis.facts)
    missed_intake, miss_needs_chair = _decompose_miss_gate(basis.facts, basis.now)
    return DecomposePlan(
        empty_needs_chair=_empty_decompose_needs_chair_actions(basis.facts),
        stalled_needs_chair=[
            *streak_needs_chair,
            *miss_needs_chair,
            *_queued_after_rows_needs_chair(basis.facts),
            *_bad_repo_needs_chair(basis.facts),
        ],
        stalled_intake=streak_stalled | missed_intake | frozenset(basis.facts.get("decompose_bad_repo", {})),
        in_flight_intake=frozenset(basis.facts.get("decompose_in_flight", {})),
    )


@dataclass(frozen=True)
class QuarantinePlan:
    releases: list[Action]  # restores of approvals an earlier release wrongly took
    widen: list[Action]
    held_needs_chair: list[Action]
    no_progress_holds: list[Action]
    review: list[Action]
    no_progress: frozenset[str]
    recover_actions: list[Action]  # plan_recover's own plan, before any gate; fill reads what it claims
    not_exited: frozenset[str]
    recovered: list[Action]  # the relaunches, retries, rescues and needs_chair that pass every gate, before the cap


def plan_quarantine_kind(basis: TickBasis) -> QuarantinePlan:
    """What recovers a quarantined, lost or stopped initiative, under every gate that holds it, and the reports of held
    files, repeated outcomes, widened tickets and review PRs."""
    facts = basis.facts
    # H4.1: an initiative whose last runs ended the same way is held for a person, and not relaunched meanwhile.
    no_progress_holds = plan_no_progress(facts)
    # Only an initiative held this tick is withheld: once its hold is visible the held gate takes over, and a hold a
    # person cleared by any route lets it launch again.
    no_progress = frozenset(action_text(a, "initiative") for a in no_progress_holds)
    widen = plan_widen(facts)
    widened = frozenset((action_text(a, "initiative"), action_text(a, "task_id")) for a in widen)
    recover_actions = plan_recover(facts, basis.now)
    lost_actions = plan_lost_runs(facts, basis.now)
    ordinary = _withhold_lost_runs(_without_widened(recover_actions, widened), basis.lost)
    pre_exit_gate = _withhold_remote_unfetched(ordinary, basis.remote_unfetched)
    run_exited = facts.get("run_exited", {})
    would_relaunch = frozenset(action_text(a, "initiative") for a in pre_exit_gate if a["kind"] == "relaunch")
    not_exited = frozenset(i for i in would_relaunch if not run_exited.get(i, False))
    blocked = basis.gated | no_progress
    recoverable = _without_gated_launches(
        _hold_for_ci([*_withhold_not_exited(pre_exit_gate, not_exited), *lost_actions], basis.held | blocked), blocked
    )
    # A blocked initiative's relaunch and its paired clear_branches go; the waiting action records why.
    recovered = _withhold_lease_held(
        [
            a
            for a in _without_deadlocked(recoverable, basis.deadlock)
            if not (a["kind"] in ("relaunch", "clear_branches") and action_text(a, "initiative") in basis.waiting_ids)
        ],
        basis.lease_held,
    )
    return QuarantinePlan(
        # No approval is released here. An approval used to go back to ready once it had held files for
        # `approval_hold_ticks` ticks, which threw finished work away because time had passed. Approved work now stops
        # holding files when its phase merges into the initiative branch, and a land that fails files a rectify task on
        # top of what is built.
        releases=chair_approval_restore.plan_restore(facts),
        widen=widen,
        held_needs_chair=plan_held_files(facts),
        no_progress_holds=no_progress_holds,
        review=plan_review(facts),
        no_progress=no_progress,
        recover_actions=recover_actions,
        not_exited=not_exited,
        recovered=recovered,
    )


@dataclass(frozen=True)
class LaunchPlan:
    launches: list[Action]  # the capped relaunches and fills with their rebases; at the hard stop, recovery's needs_chair
    lease_stuck: list[Action]
    unstarted_waiting_chair: list[Action]
    waiting_actions: list[Action]
    stuck_heads: list[Action]
    unlaunched: list[Action]
    stopped: list[Action]  # at the hard stop, every ready initiative left out with the stop as its reason
    schedule_update: list[Action]
    considered: list[Action]  # what the idle-with-ready-work rule reads as this tick's launch decisions
    launch_paused: bool


@dataclass(frozen=True)
class LaunchGates:
    """What the launch planner reads from the land, decompose and quarantine plans, and nothing more."""

    lands: tuple[Action, ...]  # the land_phase and partial_land this tick plans: their initiatives wait for the land
    stalled_intake: frozenset[str]  # intakes fill must not launch
    recovered: tuple[Action, ...]  # recovery's relaunches, retries, rescues and needs_chair, before the cap
    recover_actions: tuple[Action, ...]  # plan_recover's own plan, whose claims fill must not take
    not_exited: frozenset[str]
    no_progress: frozenset[str]


def launch_gates(land: LandPlan, decompose: DecomposePlan, quarantine: QuarantinePlan) -> LaunchGates:
    return LaunchGates(
        lands=tuple(land.lands),
        stalled_intake=decompose.stalled_intake | decompose.in_flight_intake,
        recovered=tuple(quarantine.recovered),
        recover_actions=tuple(quarantine.recover_actions),
        not_exited=quarantine.not_exited,
        no_progress=quarantine.no_progress,
    )


def plan_launch_kind(basis: TickBasis, gates: LaunchGates) -> LaunchPlan:
    """Relaunches and new epics under the launch cap, the lanes and every withheld set, and why the rest wait."""
    facts, now = basis.facts, basis.now
    waiting_actions = _without_deadlocked(_waiting_actions(basis.waiting, facts.get("waiting_reported", {})), basis.deadlock)
    unstarted_waiting_chair = _without_deadlocked(_unstarted_waiting_chair(facts["initiatives"]), basis.deadlock)
    lease_stuck = _lease_stuck_actions(facts, now)
    schedule_update = _schedule_update(facts, basis.schedule, now)
    recovered = list(gates.recovered)
    if facts["limits"]["hard_stop"]:
        # Nothing launches, so every ready initiative is left out; a pace cap of 0 names the first reason, which the stop replaces.
        stopped: list[Action] = [
            {**a, "reason": "hard stop: nothing launches until the stop lifts"}
            for a in _unlaunched_actions(facts, [], {}, {}, 0, False, 0, now, [])
        ]
        return LaunchPlan(
            launches=_needs_chair_only(recovered),
            stuck_heads=[],
            unlaunched=[],
            stopped=stopped,
            considered=recovered,
            launch_paused=True,
            lease_stuck=lease_stuck,
            unstarted_waiting_chair=unstarted_waiting_chair,
            waiting_actions=waiting_actions,
            schedule_update=schedule_update,
        )
    cap = _launch_cap(facts["limits"])
    host_free = host_free_slots(facts)
    capped_actions, consumed = _cap_launches(
        recovered, min(cap, _dispatch_room(facts["dispatch"])), facts["initiatives"], host_free, facts.get("home", {}), facts
    )
    # The cap bounds the whole fleet: a relaunch or retry placed on a lane host counts against it as a local one does.
    capped = [_with_carry(a, facts["approved"]) for a in _within_cap(capped_actions, cap)]
    # A hosted relaunch or retry takes no local lane, so it must not count against the local free-lane budget.
    kept = sum(a["kind"] in _LAUNCHES and "host" not in a for a in capped)
    # Recover already owns a relaunched or quarantined initiative this tick; fill must not launch it a second time.
    # Withheld initiatives stay in the facts so their ready tasks still block a pull.
    # A steer deferral already reports its initiative; fill would find the same overlap and report it twice.
    # An initiative being landed, or whose phase lands this tick, must not launch until the land settles; the rest of
    # its repo launches beside the land.
    decompose_only = frozenset(facts.get("remote_unfetched_decompose", ()))
    # Each set is keyed by the plain words a stuck steer head reports when it is the reason the head is left out.
    withheld_by = {
        "recovery already holds it": frozenset(
            {action_text(a, "initiative") for a in capped if a["kind"] == "relaunch" or a["kind"] == "steer_clear" or _steer_deferred(a)}
        ),
        # chair_facts imports this module, so STRANDED_CAUSE comes from chair_plan_recover, which holds the same value.
        "quarantined": frozenset(q["initiative"] for q in facts["quarantines"] if q["cause"] != STRANDED_CAUSE),
        "stranded": frozenset(q["initiative"] for q in facts["quarantines"] if q["cause"] == STRANDED_CAUSE),
        # A decompose-only unfetched run holds no epic branches, so it does not keep the initiative from launching.
        "its branches are not fetched": basis.remote_unfetched - decompose_only,
        "its last run has not exited": gates.not_exited,
        "its run is lost": basis.lost,
        "schema version death": frozenset(facts.get("schema_deaths", {})),
        "an unmet need": _unmet_needs_ids(facts["initiatives"]),
        "its repo is landing": _landing_initiatives(facts, list(gates.lands)),
        # A relaunch the budget or the loop rule refused must not go out again as a launch_epic.
        "relaunch refused by the budget or the loop rule": refused_launches(facts, now),
        "land backoff": backoff_held(facts, now),
        "waiting on a need": basis.waiting_ids,
        "its launch was refused on a held lease": basis.lease_held,
        "it is held or deferred to a later release": basis.gated,
        "its last runs ended the same way": gates.no_progress,
        # A `phase` initiative is the phase worker's to claim (F5); the tick's launch_epic leaves it alone. Its reason
        # is the one its phase rows support: waiting for a worker, or a failed or quarantined phase an operator decides.
        **_phase_withheld(facts["initiatives"]),
    }
    withheld = frozenset[str]().union(*withheld_by.values())
    claimed = claimed_by(list(gates.recover_actions), facts)
    free_lanes = _free_lanes(cap, kept, facts["dispatch"], _cap_count(capped) - kept)
    # Fill plans with the withheld set, so an initiative recovery holds does not keep others behind its surfaces.
    fill_schedule = _planned_schedule(facts, now, withheld) if withheld else basis.schedule
    planned_fill = plan_fill(
        facts, free_lanes, withheld, consumed, claimed, stalled=gates.stalled_intake, now=now, schedule=fill_schedule
    )
    # Fill places epics on lane hosts past the local lanes; what the cap has no room left for is dropped here.
    filled = _within_cap(planned_fill, cap - _cap_count(capped))
    launches = [_with_ceilings(a, facts["limits"]) for a in [*capped, *filled]]
    skips = budget_skips(facts, facts["initiatives"], now)
    no_host = _no_host(free_lanes, host_free, consumed, filled, facts["dispatch"].get("local_lanes") == "decompose")
    stuck_heads = _stuck_steer_heads(
        steer_heads(launches),
        frozenset(action_text(a, "initiative") for a in launches if _is_launch(a)),
        frozenset(r["id"] for r in facts.get("running", [])),
        {i["id"]: i for i in facts["initiatives"]},
        withheld_by,
        skips,
        no_host,
    )
    cap_left = max(0, cap - _cap_count(launches))
    unlaunched = _unlaunched_actions(
        facts, launches, withheld_by, skips, free_lanes, no_host, cap_left, now, stuck_heads, basis.schedule
    )
    # Read before the cap: a rebase starts no run, so a relaunch the cap dropped still gets its branch rebased.
    relaunching = frozenset(action_text(a, "initiative") for a in [*recovered, *launches] if _is_launch(a))
    rebases = plan_rebase(facts.get("phase_branches", []), relaunching)
    return LaunchPlan(
        launches=_with_rebases(launches, rebases),
        stuck_heads=stuck_heads,
        unlaunched=unlaunched,
        stopped=[],
        considered=[*launches, *stuck_heads, *unlaunched],
        launch_paused=False,
        lease_stuck=lease_stuck,
        unstarted_waiting_chair=unstarted_waiting_chair,
        waiting_actions=waiting_actions,
        schedule_update=schedule_update,
    )


@dataclass(frozen=True)
class HousekeepingPlan:
    stale: list[Action]
    tune: list[Action]
    stall: list[Action]
    idle_stall: list[Action]
    idle_ready: list[Action]
    login_needs_chair: list[Action]


def plan_housekeeping_kind(basis: TickBasis, launch: LaunchPlan) -> HousekeepingPlan:
    """Facts that only age: stale tickets, lane tuning, stalled runs, idle lanes, and lapsed logins and hosts."""
    facts, now = basis.facts, basis.now
    # A deferred-land deadlock is one line for the whole stall: whichever blocked task `diagnose` names, its idle_stall
    # line goes, and so do the waiting action and the `waiting on <need>` reports of the deadlocked initiative.
    idle_stall = plan_idle_stall(facts.get("idle_stall"), now) if now is not None and basis.deadlock is None else []
    return HousekeepingPlan(
        stale=plan_stale(facts, now) if now is not None else [],
        tune=plan_tune(facts, now) if now is not None else [],
        stall=plan_stall(facts.get("stall_candidates", []), now) if now is not None else [],
        idle_stall=idle_stall,
        idle_ready=plan_idle_ready(facts, launch.considered, now) if now is not None else [],
        login_needs_chair=_login_needs_chair_actions(facts, now),
    )


# Each slot of the tick's layout, in the tick's order, named by the kind that plans it. A kind a queue worker runs
# (`chair_kinds`) is dropped from the tick's list by its name here, and `plan_kind` returns exactly that kind's slots, so
# the two together always plan what the tick alone did. Every slot names a kind a worker can run: the old model's land
# slot (lands, fetch exits, the deferred-land deadlock, carries, closes) is `watch`'s, beside the red-main revert, so
# with every kind listed the tick plans nothing but the queue alarms and old-model work still lands (C6).
Segment = tuple[str, list[Action]]

# Recovery's decisions that start no run: a triage request, a hold and its announcement. They ride in the launch slot,
# in the order recovery planned them, but they are the triage's (C4), so a `quarantine` worker makes them. A relaunch,
# retry, rescue or rebuild starts a run and stays with launch (C5).
_TRIAGE_KINDS = frozenset({ActionKind.REQUEST_TRIAGE, ActionKind.HOLD_TASK, ActionKind.ANNOUNCE_HOLD})


def launch_slot_kind(action: Action, recovered: Sequence[Action]) -> str:
    """Pure. The kind that plans one action of the launch slot. A triage decision, or a quarantine of recovery's
    (`recovered`) that reaches the chair for its task, is `quarantine`'s; the rest (launches, relaunches, retries,
    rescues, decompose launches, rebases, a pull, recovery's other reports) are `launch`'s. A decompose launch was the
    decompose worker's in C4; it is `launch`'s since C5, so every run the chair starts is started by one owner and the
    cap the plan applied is the cap the lanes see (`chair_kinds`). The decompose worker keeps its gates and reports."""
    kind = action.get("kind")
    if kind in _TRIAGE_KINDS or (kind == ActionKind.NEEDS_CHAIR and "task_id" in action and action in recovered):
        return "quarantine"
    return "launch"


def _launch_slot(launches: Sequence[Action], recovered: Sequence[Action]) -> list[Segment]:
    """The launch slot, one segment per action in its own order, each named by `launch_slot_kind`."""
    return [(launch_slot_kind(a, recovered), [a]) for a in launches]


def _holder_segments(raw_facts: Facts, now: datetime | None, held: frozenset[str]) -> tuple[TickBasis, LaunchPlan, list[Segment]]:
    basis = tick_basis(raw_facts, now, held)
    watch = plan_watch_kind(basis)
    land = plan_land_kind(basis)
    decompose = plan_decompose_kind(basis)
    quarantine = plan_quarantine_kind(basis)
    launch = plan_launch_kind(basis, launch_gates(land, decompose, quarantine))
    housekeeping = plan_housekeeping_kind(basis, launch)
    segments: list[Segment] = [
        ("watch", watch.reverts),
        ("watch", land.lands),
        ("watch", land.fetch_exits),
        ("housekeeping", housekeeping.stale),
        ("housekeeping", housekeeping.tune),
        ("housekeeping", housekeeping.stall),
        ("housekeeping", housekeeping.idle_stall),
        ("housekeeping", housekeeping.idle_ready),
        ("quarantine", quarantine.releases),  # a release starts no run
        ("watch", land.deadlock_chair),
        ("watch", land.carries),
        *_launch_slot(launch.launches, quarantine.recovered),
        # phase-model initiatives: the queue a worker claims from, never a launch
        ("launch", plan_phase_queue(basis.facts, now.strftime("%Y-%m-%dT%H:%M:%SZ") if now is not None else "", basis.gated)),
        ("quarantine", quarantine.widen),
        ("housekeeping", housekeeping.login_needs_chair),
        ("decompose", decompose.empty_needs_chair),
        ("launch", launch.lease_stuck),
        ("quarantine", quarantine.held_needs_chair),
        ("quarantine", quarantine.no_progress_holds),
        ("decompose", decompose.stalled_needs_chair),
        ("quarantine", quarantine.review),
        ("launch", launch.unstarted_waiting_chair),
        ("launch", launch.waiting_actions),
        ("launch", launch.stuck_heads),
        ("launch", launch.unlaunched),
        ("watch", land.closes),
        ("launch", launch.stopped),
        ("launch", launch.schedule_update),
    ]
    # A phase initiative is the worker's for its whole life: no old-model action of any planner may name it.
    phase_ids = phase_model_ids(basis.facts)
    return basis, launch, [(kind, withhold_old_model(actions, phase_ids)) for kind, actions in segments]


def _tagged(action: Action, kind: str, tag: bool) -> Action:
    """The action marked `queue_kind` when `tag` is on and a queue worker could run its kind; else as it is."""
    return {**action, "queue_kind": kind} if tag and kind in chair_kinds.QUEUE_KINDS else action


def _plan_as_holder(
    raw_facts: Facts,
    now: datetime | None,
    held: frozenset[str] = frozenset(),
    skip: frozenset[str] = frozenset(),
    tag: bool = False,
) -> list[Action]:
    """The holder's tick, without the slots of the kinds in `skip` (those a queue worker runs). With `tag`, each action
    of a kind a queue worker could run carries that kind as `queue_kind`, named by the slot that planned it."""
    basis, launch, segments = _holder_segments(raw_facts, now, held)
    planned = [a for _kind, actions in segments for a in actions]
    # H7.1: one alarm per stall the tick sees and one all-clear per raised stall that no longer stands; a launch planned
    # this tick means the lanes are not idle. The hard stop means no launch on purpose, so only the land and
    # repeated-failure checks stand. The alarm reads every kind's slots, a worker's too: an idle line a housekeeping
    # worker sends is still the chair's idle line, so the tick does not raise a second one. The alarm is housekeeping's
    # (C6): a housekeeping worker raises it (`plan_kind`), and the tick only while it plans housekeeping.
    alarms = _stall_alarms(basis, launch, planned, now) if "housekeeping" not in skip else []
    kept = [(kind, a) for kind, actions in segments if kind not in skip for a in actions]
    return [
        *(_tagged(a, kind, tag) for kind, a in triage_first(kept, _triaged_by_worker(segments, skip))),
        *(_tagged(a, "housekeeping", tag) for a in alarms),
    ]


def _stall_alarms(basis: TickBasis, launch: LaunchPlan, planned: Sequence[Action], now: datetime | None) -> list[Action]:
    """The H7.1 stall alarm over every kind's slots, which only a planner with the clock raises."""
    return plan_stall_alarm(basis.facts, list(planned), now, launch_paused=launch.launch_paused) if now is not None else []


def _host_checks(facts: Facts, now: datetime | None) -> list[Action]:
    """The due login checks and host probes. Housekeeping's since C6, so they go on once the tick is stopped."""
    return [*_login_check_actions(facts, now), *_probe_host_actions(facts, now)]


# The triage decisions that change the state a relaunch reads: a triage request sends the task back to ready with its
# flag, a hold moves it to blocked. A relaunch performed before either would build the initiative without it.
_TRIAGE_BEFORE_RELAUNCH = frozenset({ActionKind.REQUEST_TRIAGE, ActionKind.HOLD_TASK})
# What the tick holds back for an initiative whose triage a worker owns: a launch of it (a relaunch, or a first launch
# of an initiative whose task failed before its runs were recorded) and the relaunch's paired branch clear.
_HELD_FOR_TRIAGE = frozenset({ActionKind.RELAUNCH, ActionKind.LAUNCH_EPIC, ActionKind.CLEAR_BRANCHES})


def _triaged_by_worker(segments: Sequence[Segment], skip: Collection[str]) -> frozenset[str]:
    """The initiatives with a triage request or hold in a slot the tick skips (a queue worker makes it)."""
    return frozenset(
        action_text(a, "initiative")
        for kind, actions in segments if kind in skip
        for a in actions if a.get("kind") in _TRIAGE_BEFORE_RELAUNCH
    )


def triage_first(kept: Sequence[tuple[str, Action]], triaged: Collection[str]) -> list[tuple[str, Action]]:
    """Pure. The tick's slots without the launch, relaunch and branch clear of each initiative in `triaged`.

    The tick alone plans `request_triage`, `clear_branches`, `relaunch` for one initiative and performs them in that
    order, so the relaunch picks the triaged task up. When a quarantine worker owns the triage, the tick cannot order
    its launch after the worker's write, so it holds them back for this tick; the next tick, once the worker has
    set the flag, plans no triage for that state and relaunches."""
    return [(kind, a) for kind, a in kept if not (a.get("kind") in _HELD_FOR_TRIAGE and action_text(a, "initiative") in triaged)]


def _parse_utc(ts: str | None) -> datetime | None:
    """None for an absent, unparseable or naive timestamp."""
    try:
        parsed = datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None
    return parsed if parsed is not None and parsed.tzinfo is not None else None


def plan_housekeeping(facts: Facts, now: datetime) -> list[Action]:
    """One housekeeping action when none is recorded or the last is at least housekeeping_hours old."""
    last = _parse_utc(facts["last_housekeeping_at"])
    if last is not None and now - last < timedelta(hours=facts["housekeeping_hours"]):
        return []
    return [{"kind": ActionKind.HOUSEKEEPING, "reason": f"housekeeping due: last {facts['last_housekeeping_at'] if last else 'never'}"}]


def plan_tick_held(facts: Facts, now: datetime | None = None, gate: CiGate = _UNPAUSED, tag: bool = False) -> TickPlan:
    """now is the tick's clock; without it no housekeeping, check_login, probe_host or host_back is planned.

    A kind `chair_kinds.tick_skips` names (a queue worker runs it) is not planned here; `plan_kind` plans it. With
    `tag`, each action of a kind a queue worker could run carries that kind as `queue_kind` (`tag_queue_kinds`).

    While `gate.paused`, a started initiative that waits only on a land not yet completed gets no relaunch and is
    named in `held_for_ci`; the caller reports it. An unpaused gate, or a tick the lease gates, holds nothing."""
    lease = facts["lease"]
    gated = _lease_gate(lease)
    skip = chair_kinds.tick_skips(facts)
    sweep = plan_housekeeping(facts, now) if now is not None and "housekeeping" not in skip else []
    housekeeping = [_tagged(a, "housekeeping", tag) for a in sweep]
    # The host checks are housekeeping's (C6): the tick plans them only while it plans housekeeping.
    login_checks = [_tagged(a, "housekeeping", tag) for a in _host_checks(facts, now)] if "housekeeping" not in skip else []
    held = _land_only_ids(facts["initiatives"], facts["approved"]) if gate.paused and gated is None else frozenset[str]()
    holder = _withhold_blocked_hosts(_plan_as_holder(facts, now, held, skip, tag), facts) if gated is None else []
    # A lent lease plans the routine actions, then standby last, so the tick still reads as not acting.
    lent = gated is not None and gated[0]["kind"] == "standby" and lease.get("lent", False)
    routine = _withhold_blocked_hosts(routine_only(_plan_as_holder(facts, now, skip=skip, tag=tag)), facts) if lent else []
    # a listed kind no live worker holds, or worker leases unreadable for too long: nobody plans it, so say so
    unowned = [*chair_kinds.unowned_actions(facts), *chair_kinds.unreadable_actions(facts)]
    actions = [*holder, *housekeeping, *login_checks, *unowned] if gated is None else [*routine, *gated]
    return TickPlan([stamp(a, lease["epoch"]) for a in actions], tuple(sorted(held)))


def plan_tick(facts: Facts, now: datetime | None = None) -> list[Action]:
    """The actions of `plan_tick_held` under an unpaused gate."""
    return plan_tick_held(facts, now).actions


def plan_kind(kind: str, facts: Facts, now: datetime, held: frozenset[str] = frozenset()) -> list[Action]:
    """The actions a queue worker of `kind` performs: that kind's slots of the holder's tick, in the tick's order, with
    the hosts a blocked host holds back withheld as the tick withholds them. Housekeeping also carries the periodic
    sweep (`plan_housekeeping`), which the tick drops when it skips the kind. Unstamped: the worker stamps each action
    with its own lease's epoch. A kind no worker runs plans nothing."""
    if kind not in chair_kinds.QUEUE_KINDS:
        return []
    basis, launch, segments = _holder_segments(facts, now, held)
    mine = [(k, a) for k, actions in segments if k == kind for a in actions]
    if kind == "launch":
        # A launch worker never performs a triage: whoever does (the tick or a quarantine worker) is another process,
        # so the worker holds that initiative's launch back for this pass, as the tick does (`triage_first`).
        mine = triage_first(mine, _triaged_by_worker(segments, ("quarantine",)))
    slots = _withhold_blocked_hosts([a for _k, a in mine], facts)
    if kind != "housekeeping":
        return slots
    # The tick's own housekeeping: the periodic sweep, the stall alarm over every kind's slots, and the host checks, in
    # the tick's order (`_plan_as_holder` then `plan_tick_held`).
    planned = [a for _k, actions in segments for a in actions]
    return [*slots, *_stall_alarms(basis, launch, planned, now), *plan_housekeeping(facts, now), *_host_checks(facts, now)]


def tag_queue_kinds(actions: Sequence[Action], facts: Facts, now: datetime, gate: CiGate = _UNPAUSED) -> list[Action]:
    """The tick's actions with each one a queue worker could run marked `queue_kind`, so its perform can check that
    kind's lease again just before that action.

    The kind comes from the slot that planned the action (`plan_tick_held` with `tag`), never from matching its text,
    so two identical actions of two kinds each keep their own. `actions` is the same planner's output from the same
    facts, so it lines up with the tagged plan one for one. A plan that does not line up raises `PlanMismatch`: the
    caller then performs it untagged, which keeps every action with the tick."""
    tagged = plan_tick_held(facts, now, gate, tag=True).actions
    if [_untagged(a) for a in tagged] != list(actions):
        raise PlanMismatch(f"the tick's {len(actions)} actions do not line up with the tagged plan's {len(tagged)}")
    return tagged


class PlanMismatch(ValueError):
    """The actions handed to `tag_queue_kinds` are not the tick planner's output for the same facts."""


def _untagged(action: Action) -> Action:
    return {k: v for k, v in action.items() if k != "queue_kind"}  # type: ignore[return-value]
