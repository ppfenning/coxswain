"""`cox chair status`: who runs the chair's work now. The chair lease, each queue kind's worker lease, and the units
that keep them running (C6). The cutover's check (§5.4 step 5) reads it.

Pure: the rows come in, the lines go out. Every age is on the store's clock, as the leases are; the edge
(`cli_chair_units`) reads the rows, the store's clock and the units' states.

There is no `chair_queue` table (C3 to C5 re-derive each pass from the store's rows), so a queue has no depth and no
oldest item to show; the status says so rather than print a zero that would read as an empty queue.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from agent_tools.chair_kinds import LEASE_PREFIX, QUEUE_KINDS
from harness.worker_identity import beat_age_text, worker_view

__all__ = ["LeaseRow", "Standing", "all_live", "kind_standing", "lease_line", "status_lines", "worker_lines"]

_RELEASED = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class LeaseRow:
    """One `leases` row as read: every value as the store gave it."""

    name: str
    holder: str
    epoch: int
    heartbeat_at: str
    expires_at: str


@dataclass(frozen=True)
class Standing:
    """A lease's state at the store's `now`: live, expired, released or absent, with its beat's and expiry's ages."""

    state: str
    holder: str = ""
    epoch: int = 0
    beat_age_s: float | None = None
    expires_in_s: float | None = None


def _at(raw: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(raw.strip().replace(" ", "T")) if raw else None
    except ValueError:
        return None
    if parsed is None:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def kind_standing(row: LeaseRow | None, now: datetime) -> Standing:
    """Pure. The lease's standing at `now`. A row with no holder, or one expiring at the Unix epoch, is released."""
    if row is None:
        return Standing("absent")
    expires, beat = _at(row.expires_at), _at(row.heartbeat_at)
    beat_age = (now - beat).total_seconds() if beat is not None else None
    if not row.holder or expires == _RELEASED:
        return Standing("released", row.holder, row.epoch, beat_age)
    left = (expires - now).total_seconds() if expires is not None else None
    state = "live" if left is not None and left > 0 else "expired"
    return Standing(state, row.holder, row.epoch, beat_age, left)


def lease_line(name: str, standing: Standing) -> str:
    """Pure. One lease as a line: its name, its state, its holder and epoch, and how old its last beat is."""
    if standing.state == "absent":
        return f"{name}: no lease row"
    beat = f", beat {beat_age_text(int(standing.beat_age_s))} ago" if standing.beat_age_s is not None else ""
    if standing.state == "live" and standing.expires_in_s is not None:
        tail = f", expires in {beat_age_text(int(abs(standing.expires_in_s)))}"
    elif standing.state == "expired" and standing.expires_in_s is not None:
        tail = f", expired {beat_age_text(int(abs(standing.expires_in_s)))} ago"
    else:
        tail = ""
    holder = standing.holder or "nobody"
    return f"{name}: {standing.state}, held by {holder} at epoch {standing.epoch}{beat}{tail}"


def all_live(queued: frozenset[str], kinds: Mapping[str, Standing]) -> bool:
    """Pure. Whether every listed kind has a live worker: what `cox chair status` exits 0 on."""
    return all(kinds.get(kind, Standing("absent")).state == "live" for kind in queued)


PASS_SECONDS = 300  # one chair pass; a task held longer than this by a cross-initiative need is shown as waiting
_MET_STATES = frozenset({"done", "dropped"})


def _need_ids(value: object) -> list[str]:
    """Ids in a row's `needs`, a list or its JSON text; anything else reads as none."""
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
    return [str(n) for n in cast(Sequence[object], parsed)] if isinstance(parsed, (list, tuple)) else []


def held_by_cross_needs(
    rows: Sequence[Mapping[str, object]], now: datetime, pass_s: int = PASS_SECONDS
) -> list[tuple[str, tuple[str, ...]]]:
    """Pure. `(task id, blocking ids)` for each ready task whose needs name a task of another initiative that is
    neither done nor dropped, and whose row has not changed for longer than `pass_s`; ordered by task id.

    A need that names no row at all blocks too. A row with no readable `updated_at` is not shown, as its age is unknown."""
    state_of = {str(r.get("task_id")): str(r.get("state")) for r in rows}
    own = {(str(r.get("initiative")), str(r.get("task_id"))) for r in rows}
    held = [
        (str(r.get("task_id")), tuple(blocking))
        for r in rows
        if str(r.get("state")) == "ready"
        for blocking in [
            [n for n in _need_ids(r.get("needs_json") or r.get("needs"))
             if (str(r.get("initiative")), n) not in own and state_of.get(n) not in _MET_STATES]
        ]
        for since in [_at(str(r.get("updated_at") or ""))]
        if blocking and since is not None and (now - since).total_seconds() > pass_s
    ]
    return sorted(held)


def waiting_lines(held: Sequence[tuple[str, tuple[str, ...]]], problem: str = "") -> list[str]:
    """Pure. The `waiting:` section: one line per held task naming its blocking ids; nothing when none is held.

    `problem` is why the rows could not be read, which the status says instead of leaving the section out."""
    if problem:
        return [f"waiting: cannot read the store: {problem}"]
    return ["waiting:", *(f"  {task} waits on {', '.join(ids)}" for task, ids in held)] if held else []


def _beat(age_s: int | None) -> str:
    return f"beat {beat_age_text(age_s)} ago" if age_s is not None else "beat unreadable"


def _age(view: Mapping[str, object]) -> int | None:
    age = view["beat_age_s"]
    return age if isinstance(age, int) else None


def worker_lines(workers: Sequence[Mapping[str, object]], now: str) -> list[str]:
    """Pure. The phase workers at the store's `now` (a stamp): one line each with standing, lanes and beat age, then the
    counted capacity. Display only: only an up worker's lanes count (`worker_view`) and the others are named, but no
    planning path reads worker rows today, since chair planning takes its lane counts from the configured hosts.
    No rows give no lines, not a zero."""
    if not workers:
        return []
    views = [worker_view(row, now) for row in workers]
    counted = sum(int(str(v["counted_lanes"])) for v in views)
    left = [f"{v.get('name')} {v['state']} ({_beat(_age(v))})" for v in views if v["state"] != "up"]
    total = f"  counted capacity: {counted} lane(s)" + (f"; left out: {', '.join(left)}" if left else "")
    return [
        "phase workers:",
        *(f"  {v.get('name')}: {v['state']}, {v.get('lanes')} lane(s), {_beat(_age(v))}" for v in views),
        total,
    ]


def status_lines(
    queued: frozenset[str], chair: LeaseRow | None, rows: Sequence[LeaseRow], now: datetime,
    units: Mapping[str, str] | None = None, workers: Sequence[Mapping[str, object]] = (), worker_now: str = "",
    worker_problem: str = "", waiting: Sequence[tuple[str, tuple[str, ...]]] = (), waiting_problem: str = "",
) -> list[str]:
    """Pure. The status: the setting, the chair lease, one line per kind, the phase workers when any are registered, the
    units' states when known, and the queues.

    `rows` are the `chair:<kind>` lease rows; `units` maps a unit (or launchd label) to its state, None when the
    platform has none to read. `workers` are the `workers` rows and `worker_now` the store's stamp they are aged on;
    `worker_problem` is why they could not be read, which the status says instead of leaving the section out."""
    by_kind = {row.name.removeprefix(LEASE_PREFIX): row for row in rows if row.name.startswith(LEASE_PREFIX)}
    listed = ", ".join(k for k in QUEUE_KINDS if k in queued) or "none (the tick plans every kind)"
    lines = [
        f"chair.queues: {listed}",
        f"store clock: {now.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}",
        lease_line("chair (the tick's lease)", kind_standing(chair, now)),
        "workers:",
    ]
    for kind in QUEUE_KINDS:
        standing = kind_standing(by_kind.get(kind), now)
        mark = "listed" if kind in queued else "not listed"
        lines.append(f"  {lease_line(f'{LEASE_PREFIX}{kind} ({mark})', standing)}")
    lines.extend([f"phase workers: cannot read the store: {worker_problem}"] if worker_problem else worker_lines(workers, worker_now))
    if units is not None:
        lines.append("units:")
        lines.extend(f"  {name}: {state or 'unknown'}" for name, state in units.items())
    lines.extend(waiting_lines(waiting, waiting_problem))
    lines.append("queues: no depth or oldest age to show; each pass re-derives its kind's work from the store's rows")
    standings = {kind: kind_standing(by_kind.get(kind), now) for kind in QUEUE_KINDS}
    dead = [kind for kind in QUEUE_KINDS if kind in queued and standings[kind].state != "live"]
    if dead:
        lines.append(f"NOT RUNNING: {', '.join(dead)} (listed in chair.queues, no live worker)")
    return lines
