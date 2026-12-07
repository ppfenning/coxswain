"""A cap round that asks only for fat or style approves, and the initiative review is shown what was left."""

from __future__ import annotations

from graphs.delivery import phase_review
from graphs.delivery.lifecycle_schemas import ADVERSARY_SCHEMA, REVIEW_SCHEMA
from graphs.delivery.review_fat import deferred_fat, not_carried
from harness import initiative_review
from harness.review_loop import FAT_LEFT


def _finding(kind: str, principle: str = "A8", detail: str = "a test per branch", file: str = "src/a.py") -> dict:
    return {"charter_principle": principle, "detail": detail, "file": file, "kind": kind}


def test_both_schemas_require_a_kind_from_the_four_values() -> None:
    finding = REVIEW_SCHEMA["properties"]["findings"]["items"]
    objection = ADVERSARY_SCHEMA["properties"]["objections"]["items"]
    for item in (finding, objection):
        assert "kind" in item["required"]
        assert item["properties"]["kind"]["enum"] == ["correctness", "goal", "fat", "style"]


def test_a_finding_without_a_kind_never_defers() -> None:
    assert deferred_fat([{"charter_principle": "A1", "detail": "d", "file": ""}], []) is None


def test_fat_an_earlier_phase_already_left_is_not_filed_again() -> None:
    again = deferred_fat([_finding("fat"), _finding("fat", "A1", "split it", "src/c.py")], []) or []
    carried = ["p1: fat A8: a test per branch (src/a.py)"]
    assert not_carried(again, carried) == [again[1]]
    assert not_carried(again, []) == again


def test_a_finding_is_carried_only_when_a_line_lists_it_whole() -> None:
    again = deferred_fat([_finding("fat", file="")], []) or []
    assert again
    assert not_carried(again, ["p1: fat A8: a test per branch (src/a.py)"]) == again
    assert not_carried(again, ["p1: fat A1: x (y.py); fat A8: a test per branch"]) == []


def test_a_recorded_reason_alone_is_not_carried_until_an_intake_is_filed() -> None:
    rows = [{"phase": "p1", "round": 2, "verdict": "approve", "reason": f"{FAT_LEFT}fat A8: a test per branch (src/a.py)"}]
    lines = initiative_review.fat_left(rows)
    title = initiative_review.cleanup_title("p1", "demo")
    assert initiative_review.carried_lines(lines, set(), "demo") == []
    assert initiative_review.carried_lines(lines, {title}, "demo") == lines
    assert initiative_review.carried_lines(lines, {initiative_review.cleanup_title("p1", "other")}, "demo") == []
    again = deferred_fat([_finding("fat")], []) or []
    assert not_carried(again, initiative_review.carried_lines(lines, set(), "demo")) == again
    assert not_carried(again, initiative_review.carried_lines(lines, {title}, "demo")) == []


def test_the_initiative_review_lists_the_fat_a_phase_was_approved_with_at_its_cap() -> None:
    rows = [
        {"phase": "p1", "round": 1, "verdict": "revise", "reason": "r"},
        {"phase": "p1", "round": 2, "verdict": "approve", "reason": f"{FAT_LEFT}fat A8: delete x (x.py)"},
        {"phase": "p2", "round": 1, "verdict": "approve", "reason": "the goal is met"},
        {"phase": "p3", "round": 1, "verdict": "approve", "reason": f"{FAT_LEFT}style naming: rename y"},
        {"phase": "p3", "round": 2, "verdict": "approve", "reason": "reopened, then approved clean"},
    ]
    assert initiative_review.fat_left(rows) == ["p1: fat A8: delete x (x.py)"]


def test_the_initiative_review_ticket_shows_the_fat_its_phases_left() -> None:
    args = {"phase": "initiative", "scope": "initiative", "goal": "g", "fat_left": ["p1: fat A8: delete x (x.py)"]}
    assert "- p1: fat A8: delete x (x.py)" in phase_review._ticket(args)
    assert "left standing" not in phase_review._ticket({k: v for k, v in args.items() if k != "fat_left"})
