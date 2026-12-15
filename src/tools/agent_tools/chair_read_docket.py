"""Readers for the chair's `docket` and `work_store_ready` sources.

The builder is `route.initiative_summaries`, the initiatives rows behind `route context`
(`route.context_document` assembles them into the `--json` doc). Its rows are {id, phase, ready,
awaiting_merge?}, so the ids, needs and landed sets FactsDeps asks for come from the same work
items the builder was given. The builder itself is called, never copied.

unknown: `max_in_flight` has no source in the profile or the pacing policy, so the caller passes it.
unknown: `started` is taken as any task in the initiative already in_progress, approved, done or dropped.
"""
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NotRequired, SupportsIndex, SupportsInt, TypedDict, cast

from agent_tools import epic, queue_rows, route, run_store
from agent_tools.chair_read_quarantined import WorkFiles, task_files
from agent_tools.chair_types import ReadyTask
from core.jsontypes import is_mapping

Row = Mapping[str, object]
Item = dict[str, object]  # a work item as `route.work_item` builds it, with `updated_at` and `merged` where known


class HeldRef(TypedDict):
    """A ready task held behind approved, unmerged needs of its own phase."""

    id: str
    phase: str
    needs: list[str]


class DocketInitiative(TypedDict):
    """One initiative of the docket: its ready, waiting and held tasks, and the ids of its landed ones."""

    id: str
    started: bool
    ready_tasks: list[ReadyTask]
    waiting_tasks: list[ReadyTask]
    held_tasks: list[HeldRef]
    landed: set[str]
    lane_model: NotRequired[str]  # `phase` when the initiative row was stamped so at decompose; absent means `task`
    dropped_needs: NotRequired[list[str]]  # sorted ids of dropped tasks its unbegun tasks needed; absent means none


class Docket(TypedDict):
    """The chair's docket: the initiatives rows, the lanes in use and the lane cap."""

    initiatives: list[DocketInitiative]
    busy_lanes: int
    max_in_flight: int


_BEGUN = frozenset({"in_progress", "approved"}) | route.TERMINAL


def str_items(value: object) -> list[str]:
    """`value` as a list of strings; a value that is not iterable raises TypeError, as `list(value)` did."""
    if not isinstance(value, Iterable):
        raise TypeError(f"'{type(value).__name__}' object is not iterable")
    return [str(v) for v in cast(Iterable[object], value)]


def _task(i: Row) -> ReadyTask:
    return {"id": str(i["id"]), "phase": str(i["phase"]), "needs": str_items(i["needs"]), "requires": queue_rows.requires_of(i)}


def _held_needs(task: Row, own: Sequence[Row]) -> list[str]:
    """Ids in `task`'s needs that sit in the task's own phase and are approved, not merged and not done, in needs order."""
    held = {str(i["id"]) for i in own if i["phase"] == task["phase"] and i["state"] == "approved" and not i.get("merged")}
    return [n for n in str_items(task["needs"]) if n in held]


def _held_task(i: Row, own: Sequence[Row]) -> HeldRef:
    return {"id": str(i["id"]), "phase": str(i["phase"]), "needs": _held_needs(i, own)}


def _land_at_of(land_at: Mapping[str, str] | None, initiative: str) -> str:
    """No mapping keeps the strict `route.DEFAULT_LAND_AT`; a mapping that omits `initiative` reads as ticket."""
    return route.DEFAULT_LAND_AT if land_at is None else land_at.get(initiative, "initiative")


def without_dropped_needs(items: Sequence[Row]) -> list[dict[str, object]]:
    """Copies of `items` whose needs lack the id of every dropped item, in any initiative; other needs keep their order.

    A dropped task never lands, so a need on it could never be met. Every reader of needs takes its items through here.
    A copy that lost a need names the ids it lost under `dropped_needs`, so the chair can say why the need went."""
    dropped = {str(i["id"]) for i in items if i["state"] == "dropped"}

    def copy(item: Row) -> dict[str, object]:
        needs = str_items(item["needs"])
        lost = [n for n in needs if n in dropped]
        kept = {**item, "needs": [n for n in needs if n not in dropped]}
        return {**kept, "dropped_needs": lost} if lost else kept

    return [copy(i) for i in items]


def _initiative_row(summary: Row, items: Sequence[Row], land_at: str = route.DEFAULT_LAND_AT) -> DocketInitiative:
    own = [i for i in items if i["initiative"] == summary["id"]]
    landed = {str(i["id"]) for i in own if route.is_met_need(i, land_at=land_at)}
    held = [i for i in own if i["state"] == "ready" and _held_needs(i, own)]
    held_ids = {i["id"] for i in held}
    ready = [
        i for i in own
        if summary["ready"] and i["phase"] == summary["phase"] and i["state"] == "ready" and set(str_items(i["needs"])) <= landed
        and i["id"] not in held_ids
    ]
    # A ready task behind a need that has not landed is carried, not dropped, so the planner can report it.
    # A held task stays here only while its approved need is unlanded (land_at task). At ticket or level the need
    # is landed, so the task shows in `held_tasks` alone.
    waiting = [i for i in own if i["state"] == "ready" and not set(str_items(i["needs"])) <= landed]
    row: DocketInitiative = {
        "id": str(summary["id"]),
        "started": any(i["state"] in _BEGUN for i in own),
        "ready_tasks": [_task(i) for i in ready],
        "waiting_tasks": [_task(i) for i in waiting],
        "held_tasks": [_held_task(i, own) for i in held],
        "landed": landed,
    }
    lost = sorted({n for i in own if i["state"] not in _BEGUN for n in str_items(i.get("dropped_needs") or [])})
    if lost:
        row["dropped_needs"] = lost
    return row


def _priority(item: Row) -> int:
    """An item's `priority`; a missing key or a value that is not an int reads as 0."""
    value = item.get("priority") or 0
    if not isinstance(value, (str, bytes, bytearray, SupportsInt, SupportsIndex)):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _launchable(row: DocketInitiative, items: Sequence[Row]) -> list[Row]:
    """The items behind `row`'s `ready_tasks`: ready, needs landed, not held, not leased."""
    ids = {t["id"] for t in row["ready_tasks"]}
    return [i for i in items if i["initiative"] == row["id"] and i["id"] in ids]


def _initiative_priority(row: DocketInitiative, items: Sequence[Row]) -> int:
    """The highest priority among `row`'s launchable items, 0 when it has none."""
    return max((_priority(i) for i in _launchable(row, items)), default=0)


def _age(value: object) -> datetime | None:
    """An `updated_at` as an aware UTC datetime; naive reads as UTC, and anything unparseable reads as None."""
    if isinstance(value, datetime):
        parsed: datetime | None = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            parsed = None
    else:
        parsed = None
    return None if parsed is None else (parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC))


def _ready_age(row: DocketInitiative, items: Sequence[Row]) -> datetime | None:
    """The earliest `updated_at` among `row`'s launchable items, None when none has one."""
    return min((a for i in _launchable(row, items) if (a := _age(i.get("updated_at"))) is not None), default=None)


_NO_AGE = datetime.max.replace(tzinfo=UTC)


def _by_priority(rows: Sequence[DocketInitiative], items: Sequence[Row]) -> list[DocketInitiative]:
    """`rows` by priority descending, then oldest launchable task first with no age last, then id ascending."""
    return sorted(rows, key=lambda r: (-_initiative_priority(r, items), _ready_age(r, items) or _NO_AGE, r["id"]))


def _initiative_rows(
    summaries: Sequence[Row], items: Sequence[Row], land_at: Mapping[str, str] | None = None
) -> list[DocketInitiative]:
    """One row per summary, then one per initiative `initiative_summaries` omitted that holds a waiting task.

    Wrong belief this guards: that an initiative missing from the summaries has nothing to report. The builder
    omits one whose only ready task waits on an unlanded need, and the chair must still say what it waits on."""
    listed = {s["id"] for s in summaries}
    omitted = sorted({str(i["initiative"]) for i in items if i["state"] == "ready" and i["initiative"] not in listed})
    held = [
        _initiative_row({"id": initiative, "phase": None, "ready": 0}, items, _land_at_of(land_at, initiative))
        for initiative in omitted
    ]
    rows = [
        *(_initiative_row(s, items, _land_at_of(land_at, str(s["id"]))) for s in summaries),
        *(row for row in held if row["waiting_tasks"]),
    ]
    return _by_priority(rows, items)


def docket_from_builder(
    summaries: Sequence[Row],
    items: Sequence[Row],
    busy_lanes: int,
    max_in_flight: int,
    land_at: Mapping[str, str] | None = None,
) -> Docket:
    """`summaries` is `route.initiative_summaries(items)`; `items` are the work items it was built from.

    `land_at` maps initiative id to its land_at; None keeps every initiative strict, and an id missing from a
    given mapping reads as ticket."""
    return {
        "initiatives": _initiative_rows(summaries, items, land_at),
        "busy_lanes": busy_lanes,
        "max_in_flight": max_in_flight,
    }


def work_store_ready(docket: Docket) -> bool:
    return any(i["ready_tasks"] for i in docket["initiatives"])


def is_claimed(row: Row, now: str) -> bool:
    if not row["holder"]:
        return False
    expires_at = row["expires_at"]
    if not isinstance(expires_at, str):
        raise TypeError(f"'>' not supported between instances of '{type(expires_at).__name__}' and 'str'")
    return expires_at > now


def _item_of(row: Row) -> Item:
    extra = row.get("extra")
    return {
        "id": row["task_id"], "initiative": row["initiative"], "phase": row["phase"], "state": row["state"],
        "merged": route.is_merged(row), "needs": str_items(row["needs"]), "requires": queue_rows.row_requires(row),
        "priority": row.get("priority", extra.get("priority") if is_mapping(extra) else None),
        "updated_at": row.get("updated_at"),
    }


def _with_item_ages(items: Sequence[Row], aged: Sequence[Row]) -> list[Item]:
    """`items` lacking `updated_at` take it from the `aged` work item with the same initiative and id."""
    ages = {(a["initiative"], a["id"]): a.get("updated_at") for a in aged}
    return [{**i, "updated_at": i.get("updated_at") or ages.get((i["initiative"], i["id"]))} for i in items]


def _summaries_by_land_at(items: Sequence[Item], land_at: Mapping[str, str]) -> list[Item]:
    """`route.initiative_summaries` run once per initiative, each under its own land_at; an id not in `land_at` keeps the default."""
    return [
        summary
        for initiative in sorted({str(i["initiative"]) for i in items})
        for summary in route.initiative_summaries(
            [i for i in items if i["initiative"] == initiative], land_at=land_at.get(initiative, route.DEFAULT_LAND_AT)
        )
    ]


def docket_from_rows(
    rows: Sequence[Row], now: str, aged: Sequence[Row] = (), land_at: Mapping[str, str] | None = None
) -> list[DocketInitiative]:
    """The builder's `initiatives` over the task rows, less each task a live lease holds (`holder` set, `expires_at` after ISO `now`).

    Queue rows carry no `updated_at` (`run_store._QUEUE_COLUMNS`), so ages come from `aged`, the `docket_work_items` rows,
    unless a queue row supplies one. Ordering runs after the lease filter, so a leased task never sets an age.

    `land_at` maps initiative id to its land_at. None, or an id missing from it, keeps `route.DEFAULT_LAND_AT`.

    An initiative whose own row is stamped `lane_model: phase` carries `lane_model`; every other one has no key."""
    tasks = [r for r in rows if r["kind"] == "task"]
    phase_lane = {
        str(r["initiative"]) for r in rows if r["kind"] == "initiative" and queue_rows.lane_model_of_row(r) == "phase"
    }
    items = _with_item_ages([_item_of(r) for r in tasks], aged)
    claimed = {(r["initiative"], r["task_id"]) for r in tasks if is_claimed(r, now)}
    judged = (
        None if land_at is None
        else {str(i["initiative"]): land_at.get(str(i["initiative"]), route.DEFAULT_LAND_AT) for i in items}
    )
    # The builder counts a need on a task of another initiative as unmet even when that task is dropped, so
    # the summaries and the rows are both built from items with dropped ids already removed from needs.
    unblocked = without_dropped_needs(items)
    summaries = route.initiative_summaries(unblocked) if judged is None else _summaries_by_land_at(unblocked, judged)
    unclaimed: list[DocketInitiative] = [
        {
            **i,
            "ready_tasks": [t for t in i["ready_tasks"] if (i["id"], t["id"]) not in claimed],
            "waiting_tasks": [t for t in i["waiting_tasks"] if (i["id"], t["id"]) not in claimed],
        }
        for i in _initiative_rows(summaries, unblocked, judged)
    ]
    for entry in unclaimed:
        if entry["id"] in phase_lane:
            entry["lane_model"] = "phase"
    return _by_priority(unclaimed, items)


def docket_text(p: Path) -> str | None:
    try:
        return p.read_text()
    except OSError:
        return None


def _with_store_ages(items: Sequence[Item], rows: Sequence[Row]) -> list[Item]:
    """`items` with `updated_at` from the store row for the same initiative and task; an item with no row keeps its own."""
    ages = {(r.get("initiative"), r.get("task_id")): r.get("updated_at") for r in rows}
    return [{**i, "updated_at": ages.get((i["initiative"], i["id"])) or i.get("updated_at")} for i in items]


def docket_work_items(
    ws: Path, mode: str, files: WorkFiles | None = None, store_rows: Sequence[Row] | None = None,
) -> list[Item]:
    """Every work item under `work/<initiative>/<phase>/<task>.md`, its state from the store under mode "store".

    `files` and `store_rows` stand in for the work-file and store reads when a tick already holds them."""
    texts = (
        task_files(ws, files) if files is not None
        else {p: t for p in sorted((ws / "work").glob("*/*/*.md")) if (t := docket_text(p)) is not None}
    )
    items = [
        route.work_item(route.parse_frontmatter(text)[0], initiative=p.parent.parent.name, phase_dir=p.parent.name, stem=p.stem)
        for p, text in texts.items()
        if p.name != "initiative.md"
    ]
    rows = store_rows if store_rows is not None else (run_store.work_items(ws / "runs") if mode == "store" else [])
    return _with_store_ages(route.with_store_states(items, rows, mode), rows)


def local_runs(runs_dir: Path, now: str) -> tuple[int, set[str]]:
    """Edge. How many local pidfile runs are live, and every run a local pidfile names."""
    local = {p.stem: route.parse_pid(t) for p in sorted(runs_dir.glob("*.pid")) if (t := docket_text(p)) is not None}
    live = [rid for rid, pid in local.items() if epic.run_live(pid, runs_dir / f"{rid}.pid", now=now)]
    return len(live), set(local)


def busy_lane_count(runs_dir: Path, now: str) -> int:
    """Runs with a live local pidfile, plus live store leases no local pidfile names."""
    live, named = local_runs(runs_dir, now)
    return live + len(run_store.remote_lanes(run_store.live_lanes(runs_dir, now), named))


def read_docket(
    ws: Path, mode: str, max_in_flight: int, now: Callable[[], datetime] = lambda: datetime.now(UTC),
    files: WorkFiles | None = None, store_rows: Sequence[Row] | None = None,
) -> Docket:
    """Edge: the builder over the workspace `ws` and its store. `mode` is `work_state.work_state_mode`'s answer."""
    items = docket_work_items(ws, mode, files, store_rows)
    busy = busy_lane_count(ws / "runs", now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    unblocked = without_dropped_needs(items)
    return docket_from_builder(route.initiative_summaries(unblocked), unblocked, busy, max_in_flight)


def docket_source(ws: Path, mode: str, max_in_flight: int) -> Callable[[], Docket]:
    return lambda: read_docket(ws, mode, max_in_flight)


def work_store_ready_source(ws: Path, mode: str, max_in_flight: int) -> Callable[[], bool]:
    return lambda: work_store_ready(read_docket(ws, mode, max_in_flight))
