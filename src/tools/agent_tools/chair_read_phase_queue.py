"""The tick's read of the phase queue: the stored `phase_queue` rows, the lane-prerequisite gate, and which
initiatives are on the phase model or closed, and each one's `target_release`, explicit priority and intake `kind`
(the queue's order, `chair_phase_queue.order`), from the work-item rows the tick already read (no second read); and,
for the initiative review (D2), the phase initiatives' landing records and their own review rounds."""

from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_tools import chair_capacity, open_queue_priority, queue_rows, release_gate, run_store
from agent_tools.chair_types import PhaseQueueFacts


def initiative_sets(heads: Sequence[Mapping[str, object]]) -> tuple[list[str], list[str]]:
    """Pure. From the work-item rows: the initiatives stamped `lane_model: phase`, and those done or dropped."""
    own = [r for r in heads if r.get("kind") == "initiative"]
    phase = sorted(str(r["initiative"]) for r in own if queue_rows.lane_model_of_row(r) == "phase")
    closed = sorted(str(r["initiative"]) for r in own if r.get("state") in ("done", "dropped"))
    return phase, closed


_OPEN = frozenset({"todo", "ready", "in_progress"})


def _int(value: object) -> int:
    try:
        return int(str(value).strip()) if value not in (None, "") else 0
    except ValueError:
        return 0


def initiative_priorities(heads: Sequence[Mapping[str, object]]) -> dict[str, int]:
    """Pure. Each initiative's explicit priority, higher first: the highest `priority` among its open task rows, as the
    docket ranks it (`chair_read_docket._by_priority`, which `cox route priority` sets on every item of one). An
    initiative with no open task, or none with a priority, is left out (0). A value that is not a whole number reads 0."""
    out: dict[str, int] = {}
    for row in heads:
        if row.get("kind") == "task" and row.get("state") in _OPEN and (value := _int(row.get("priority"))):
            initiative = str(row.get("initiative"))
            out[initiative] = max(value, out.get(initiative, value))
    return out


def initiative_pins(heads: Sequence[Mapping[str, object]]) -> list[str]:
    """Pure. The initiatives with a task row in the queue's `_OPEN` states (todo, ready, in_progress, as `initiative_priorities` reads) whose `extra.pinned` is true."""
    # Not `open_queue_priority.pinned_ids`: the listing's OPEN_TASK_STATES (ready, approved, quarantined) is a different set,
    # and a pinned initiative whose open phases are todo or in_progress must stay pinned for the claim order.
    return sorted({
        str(row.get("initiative"))
        for row in heads
        if row.get("kind") == "task" and row.get("state") in _OPEN and open_queue_priority.is_pinned(row.get("extra"))
    })


def read_phase_queue(runs_dir: Path, profile: Mapping[str, object], work_rows: Sequence[Mapping[str, object]]) -> PhaseQueueFacts:
    """Edge. `work_rows` is the tick's own cached read of `work_items`. When `phase_queue` cannot be read the fact says
    so (`readable` False): the phase model is still known from `work_rows`, so the old-model gate holds, and the
    planner writes nothing to a queue it could not read."""
    from harness import store_api

    phase, closed = initiative_sets(work_rows)
    url = run_store.store_url_for(runs_dir)
    rows = store_api.phase_queue_rows(url)
    review = store_api.phase_review_facts(url, phase)
    unread = (store_api.Failed, store_api.NotAvailable)
    rollups, tasks = review if not isinstance(review, unread) else ([], [])
    whole = store_api.initiative_review_facts(url, phase)  # unread: no record is assembled, so no review is planned
    records, rounds = whole if not isinstance(whole, unread) else ([], {})
    return {
        "rows": rows if not isinstance(rows, unread) else [],
        "readable": not isinstance(rows, unread) and not isinstance(review, unread),
        "lane_prereqs": chair_capacity.chair_lane_prereqs(profile),
        "phase_initiatives": phase, "closed": closed, "tasks": tasks, "rollups": rollups,
        "records": [dict(r) for r in records], "initiative_rounds": rounds,
        "releases": release_gate.initiative_values(work_rows, "target_release"),
        "priorities": initiative_priorities(work_rows),
        "pinned": initiative_pins(work_rows),
        "kinds": release_gate.initiative_values(work_rows, "kind"),
    }
