"""Initiative review rows and revision rows are ordered as build phases are: band, then explicit priority, then first seen."""

from agent_tools import chair_initiative_review as cir
from agent_tools import chair_phase_queue as cpq
from agent_tools.chair_read_phase_queue import initiative_priorities
from harness import initiative_review as ir

NOW = "2026-12-15T10:00:00Z"


def _record(initiative: str, *phases: str) -> dict:
    return {"initiative": initiative, "repo": "~/src/app", "branch": f"init/{initiative}", "parent": "main",
            "state": "building", "lane_model": "phase",
            "phases": {p: {"state": "merged", "tip": f"{p}-tip"} for p in phases}}


def _tasks(initiative: str, *phases: str) -> list[dict]:
    return [{"initiative": initiative, "task_id": f"{p}-t", "phase": p, "state": "approved", "merged_commit": ""}
            for p in phases]


def _done(initiative: str, *phases: str, at: str = "2026-12-01T00:00:00Z") -> list[dict]:
    return [{"initiative": initiative, "phase": p, "kind": "build", "state": "finished", "outcome": "approved",
             "band": 1, "seq": n, "repo": "~/src/app", "queued_at": at} for n, p in enumerate(phases)]


def _changes(initiatives: dict[str, tuple[str, ...]], stored: list[dict], priorities=None, kinds=None) -> list[dict]:
    records = [_record(i, *ps) for i, ps in initiatives.items()]
    tasks = [t for i, ps in initiatives.items() for t in _tasks(i, *ps)]

    def place(rows):
        return cpq.placements(rows, stored, {}, kinds or {}, NOW, priorities or {})

    return cir.review_changes(records, tasks, stored, {}, lambda repo: [], (), place)


def _at(changes: list[dict]) -> dict[str, tuple[int, int]]:
    return {c["initiative"]: (c["band"], c["seq"]) for c in changes if c["op"] == "insert"}


MANY = {"big": ("p1", "p2", "p3", "p4"), "small": ("p1",)}
STORED = [*_done("big", "p1", "p2", "p3", "p4"), *_done("small", "p1", at="2026-12-02T00:00:00Z")]


def test_the_higher_priority_review_gets_the_lower_seq_whatever_the_phase_counts():
    by_first_seen = _at(_changes(MANY, STORED))
    assert by_first_seen["big"][1] < by_first_seen["small"][1]  # first seen decides at equal priority
    raised = _at(_changes(MANY, STORED, priorities={"small": 5}))
    assert raised["small"] == (1, 0) and raised["big"] == (1, 1)


def test_an_operator_top_move_puts_a_review_ahead_of_the_others_in_its_band():
    three = {**MANY, "late": ("p1", "p2")}
    stored = [*STORED, *_done("late", "p1", "p2", at="2026-12-03T00:00:00Z")]
    assert _at(_changes(three, stored))["late"] == (1, 2)
    topped = _at(_changes(three, stored, priorities={"late": 1}))
    assert topped["late"] == (1, 0)
    assert sorted(topped.values()) == [(1, 0), (1, 1), (1, 2)]


def test_a_bug_or_hotfix_initiative_s_review_stays_in_band_zero_and_the_rest_in_band_one():
    placed = _at(_changes(MANY, STORED, priorities={"big": 9}, kinds={"small": "bug"}))
    assert placed["small"][0] == 0 and placed["big"][0] == 1
    hotfix = _at(_changes(MANY, STORED, kinds={"big": "Hotfix"}))
    assert hotfix["big"][0] == 0 and hotfix["small"][0] == 1


def test_a_revision_row_is_placed_as_a_review_row_is():
    revision = ir.revision_task("big", 1, {"phase": ir.QUEUE_PHASE, "reason": "dedupe", "review": {"findings": []}})
    review = {"initiative": "big", "phase": ir.QUEUE_PHASE, "kind": ir.KIND, "state": "finished", "outcome": "revised",
              "band": 1, "seq": 9, "claim_epoch": 1, "repo": "~/src/app", "queued_at": "2026-12-01T00:00:00Z"}
    rounds = {"big": [{"round": 1, "verdict": "revise", "reason": "r1", "head_sha": "h1", "revision_json": revision,
                       "cost_usd": 0.0}]}
    stored = [*STORED, review]
    records = [_record("big", *MANY["big"]), _record("small", "p1")]
    tasks = [*_tasks("big", *MANY["big"]), *_tasks("small", "p1")]
    for priorities, want in (({}, (1, 0)), ({"small": 3}, (1, 1))):
        def place(rows, priorities=priorities):
            return cpq.placements(rows, stored, {}, {}, NOW, priorities)

        found = cir.review_changes(records, tasks, stored, rounds, lambda repo: [], (), place)
        (write,) = [c for c in found if c["op"] == ir.REVISE_OP]
        assert (write["row"]["band"], write["row"]["seq"]) == want
        (insert,) = [c for c in found if c["op"] == "insert"]
        assert insert["initiative"] == "small" and (insert["band"], insert["seq"]) == (1, 1 - want[1])


def _work(initiative: str, *phases: str, priority: int) -> list[dict]:
    """Work-store task rows of an assembled initiative: every task approved, each carrying `cox route priority`'s value."""
    return [{"kind": "task", "initiative": initiative, "phase": p, "state": "approved", "priority": priority} for p in phases]


def test_an_open_revision_task_with_no_priority_keeps_the_priority_its_approved_tasks_carry():
    """The revision task is written with no priority, so the read must not drop the approved tasks' 5."""
    revision = {"kind": "task", "initiative": "small", "phase": "revise-1", "state": "ready"}
    work = [*_work("big", *MANY["big"], priority=0), *_work("small", *MANY["small"], priority=5), revision]
    priorities = initiative_priorities(work)
    assert priorities == {"small": 5}
    rows = [{"initiative": i, "phase": "revise-1", "kind": "build", "band": 1, "seq": 0} for i in ("big", "small")]
    placed = cpq.placements(rows, STORED, {}, {}, NOW, priorities)
    assert placed[("small", "revise-1")] < placed[("big", "revise-1")]


def test_the_priority_an_assembled_initiative_s_approved_tasks_carry_ranks_its_review_from_the_work_rows():
    """No literal priorities: the tick's read (`initiative_priorities`) over approved tasks, then the queue's order."""
    work = [*_work("big", *MANY["big"], priority=0), *_work("small", *MANY["small"], priority=5)]
    placed = _at(_changes(MANY, STORED, priorities=initiative_priorities(work)))
    assert placed["small"] == (1, 0) and placed["big"] == (1, 1)


def _review_row(initiative: str, seq: int) -> dict:
    return {"initiative": initiative, "phase": ir.QUEUE_PHASE, "kind": ir.KIND, "state": "ready", "outcome": "",
            "band": 1, "seq": seq, "claim_epoch": 0, "repo": "~/src/app", "requires_json": []}


def test_the_tick_moves_a_stored_ready_review_to_the_front_after_an_operator_top_move():
    """Through the planner, as a tick runs it: `old`'s review was queued first, then `cox route priority --top` put 1
    on every task of `top`. The tick reads that from the approved tasks and moves `top`'s stored review to seq 0,
    ahead of `old`'s and of a new build phase of `fresh`."""
    work = [*_work("old", "p1", priority=0), *_work("top", "p1", priority=1),
            {"kind": "task", "initiative": "fresh", "phase": "p1", "state": "ready", "priority": 0}]
    stored = [*_done("old", "p1"), *_done("top", "p1", at="2026-12-02T00:00:00Z"), _review_row("old", 0),
              _review_row("top", 1)]
    queue = {"rows": stored, "readable": True, "lane_prereqs": False, "phase_initiatives": ["old", "top", "fresh"],
             "closed": [], "priorities": initiative_priorities(work), "records": [_record("old", "p1"), _record("top", "p1")],
             "tasks": [*_tasks("old", "p1"), *_tasks("top", "p1")], "initiative_rounds": {}}
    fresh = {"id": "fresh", "repo": "~/src/app", "lane_model": "phase",
             "phases": [{"phase": "p1", "ready_tasks": [{"id": "t1", "requires": []}]}]}
    facts = {"phase_queue": queue, "initiatives": [fresh], "limits": {"hard_stop": False}}
    [action] = cpq.plan(facts, NOW)  # type: ignore[arg-type]
    changes = action["changes"]  # type: ignore[index]
    moved = {c["initiative"]: c["seq"] for c in changes if c["op"] == "update" and c["phase"] == ir.QUEUE_PHASE}
    assert moved == {"top": 0, "old": 1}
    (insert,) = [c for c in changes if c["op"] == "insert"]
    assert (insert["initiative"], insert["seq"]) == ("fresh", 2)
