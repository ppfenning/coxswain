"""A cap round that asks only for fat or style approves, and the initiative review is shown what was left."""

from __future__ import annotations

from graphs.delivery import phase_review
from graphs.delivery.lifecycle_schemas import ADVERSARY_SCHEMA, REVIEW_SCHEMA
from graphs.delivery.review_fat import deferred_fat, deferred_fat_text, not_carried
from harness import initiative_review
from harness.review_loop import FAT_LEFT


def _finding(kind: str, principle: str = "A8", detail: str = "a test per branch", file: str = "src/a.py") -> dict:
    return {"charter_principle": principle, "detail": detail, "file": file, "kind": kind}


def _objection(kind: str, claim: str = "the helper is unused") -> dict:
    return {"claim": claim, "why_wrong": "nothing calls it", "kind": kind}


def test_both_schemas_require_a_kind_from_the_four_values() -> None:
    finding = REVIEW_SCHEMA["properties"]["findings"]["items"]
    objection = ADVERSARY_SCHEMA["properties"]["objections"]["items"]
    for item in (finding, objection):
        assert "kind" in item["required"]
        assert item["properties"]["kind"]["enum"] == ["correctness", "goal", "fat", "style"]


def test_all_fat_findings_defer_with_the_item_shape() -> None:
    assert deferred_fat([_finding("fat"), _finding("style", "naming", "rename x", "src/b.py")], []) == [
        {"kind": "fat", "charter_principle": "A8", "detail": "a test per branch", "file": "src/a.py"},
        {"kind": "style", "charter_principle": "naming", "detail": "rename x", "file": "src/b.py"},
    ]


def test_a_fat_objection_defers_as_a_claim() -> None:
    assert deferred_fat([_finding("fat")], [_objection("fat")]) == [
        {"kind": "fat", "charter_principle": "A8", "detail": "a test per branch", "file": "src/a.py"},
        {"kind": "fat", "claim": "the helper is unused", "detail": "nothing calls it", "file": ""},
    ]


def test_one_correctness_or_goal_finding_blocks_deferral() -> None:
    assert deferred_fat([_finding("fat"), _finding("correctness")], []) is None
    assert deferred_fat([_finding("goal")], []) is None
    assert deferred_fat([_finding("fat")], [_objection("correctness")]) is None


def test_no_findings_and_no_objections_never_defer() -> None:
    assert deferred_fat([], []) is None


def test_a_finding_without_a_kind_never_defers() -> None:
    assert deferred_fat([{"charter_principle": "A1", "detail": "d", "file": ""}], []) is None


def test_fat_an_earlier_phase_already_left_is_not_filed_again() -> None:
    again = deferred_fat([_finding("fat"), _finding("fat", "A1", "split it", "src/c.py")], []) or []
    carried = ["p1: fat A8: a test per branch (src/a.py)"]
    assert not_carried(again, carried) == [again[1]]
    assert not_carried(again, []) == again


def test_the_deferred_text_lists_each_deferred_finding() -> None:
    deferred = deferred_fat([_finding("fat"), _finding("style", "naming", "rename x", "")], [])
    assert deferred_fat_text(deferred or []) == "fat A8: a test per branch (src/a.py); style naming: rename x"


def test_the_initiative_review_lists_the_fat_a_phase_was_approved_with_at_its_cap() -> None:
    rows = [
        {"phase": "p1", "round": 1, "verdict": "revise", "reason": "r"},
        {"phase": "p1", "round": 2, "verdict": "approve", "reason": f"{FAT_LEFT}fat A8: delete x (x.py)"},
        {"phase": "p2", "round": 1, "verdict": "approve", "reason": "the goal is met"},
        {"phase": "p3", "round": 1, "verdict": "approve", "reason": f"{FAT_LEFT}style naming: rename y"},
        {"phase": "p3", "round": 2, "verdict": "approve", "reason": "reopened, then approved clean"},
        {"phase": "", "round": 1, "verdict": "approve", "reason": f"{FAT_LEFT}its own review's row"},
    ]
    assert initiative_review.fat_left(rows) == ["p1: fat A8: delete x (x.py)"]


def test_the_initiative_review_ticket_shows_the_fat_its_phases_left() -> None:
    args = {"phase": "initiative", "scope": "initiative", "goal": "g", "fat_left": ["p1: fat A8: delete x (x.py)"]}
    assert "- p1: fat A8: delete x (x.py)" in phase_review._ticket(args)
    assert "left standing" not in phase_review._ticket({k: v for k, v in args.items() if k != "fat_left"})
