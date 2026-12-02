"""A cap round that asks only for fat or style approves, and the initiative review is shown what was left."""

from __future__ import annotations

from graphs.delivery import phase_review
from graphs.delivery.lifecycle_schemas import ADVERSARY_SCHEMA, REVIEW_SCHEMA
from graphs.delivery.review_fat import deferred_fat, deferred_fat_row
from harness import initiative_review, review_loop
from harness.review_loop import BUDGET_SPENT, FAT_LEFT, Progress, Round


def _finding(kind: str, principle: str = "A8", detail: str = "a test per branch", file: str = "src/a.py") -> dict:
    return {"charter_principle": principle, "detail": detail, "file": file, "kind": kind}


def _review(*findings: dict, verdict: str = "revise") -> dict:
    return {"verdict": verdict, "findings": list(findings), "rationale": "the round"}


def _objection(kind: str, claim: str = "the helper is unused") -> dict:
    return {"claim": claim, "why_wrong": "nothing calls it", "kind": kind}


def _adversary(*objections: dict) -> dict:
    return {"verdict": "revise", "objections": list(objections), "strongest_objection": "the first one"}


def test_both_schemas_require_a_kind_from_the_four_values() -> None:
    finding = REVIEW_SCHEMA["properties"]["findings"]["items"]
    objection = ADVERSARY_SCHEMA["properties"]["objections"]["items"]
    for item in (finding, objection):
        assert "kind" in item["required"]
        assert item["properties"]["kind"]["enum"] == ["correctness", "goal", "fat", "style"]


def test_all_fat_findings_defer_with_the_item_shape() -> None:
    assert deferred_fat(_review(_finding("fat"), _finding("style", "naming", "rename x", "src/b.py")), None) == [
        {"kind": "fat", "charter_principle": "A8", "detail": "a test per branch", "file": "src/a.py"},
        {"kind": "style", "charter_principle": "naming", "detail": "rename x", "file": "src/b.py"},
    ]


def test_a_fat_objection_defers_as_a_claim() -> None:
    assert deferred_fat(_review(_finding("fat")), _adversary(_objection("fat"))) == [
        {"kind": "fat", "charter_principle": "A8", "detail": "a test per branch", "file": "src/a.py"},
        {"kind": "fat", "claim": "the helper is unused", "detail": "nothing calls it", "file": ""},
    ]


def test_one_correctness_or_goal_finding_blocks_deferral() -> None:
    assert deferred_fat(_review(_finding("fat"), _finding("correctness")), None) is None
    assert deferred_fat(_review(_finding("goal")), None) is None


def test_an_empty_findings_list_never_defers() -> None:
    assert deferred_fat(_review(), None) is None
    assert deferred_fat(_review(), _adversary()) is None


def test_a_reject_never_defers() -> None:
    assert deferred_fat(_review(_finding("fat"), verdict="reject"), None) is None


def test_a_finding_without_a_kind_never_defers() -> None:
    assert deferred_fat(_review({"charter_principle": "A1", "detail": "d", "file": ""}), None) is None


def test_the_evidence_row_lists_each_deferred_finding() -> None:
    row = deferred_fat_row(deferred_fat(_review(_finding("fat"), _finding("style", "naming", "rename x", "")), None))
    assert row == {
        "check": "fat deferred at cap",
        "output": "fat A8: a test per branch (src/a.py); style naming: rename x",
    }


def _at_the_cap(output: dict) -> tuple[str, str]:
    """`recorded`'s (verdict, reason) for round 3 of a phase whose rounds 1 and 2 revised and were each revised."""
    verdict, reason, _ = review_loop.recorded(
        [Round(1, "revise"), Round(2, "revise")], 3, "revise", "still open", Progress.of([1, 2], []), output=output
    )
    return verdict, reason


def test_a_cap_round_hands_back_the_fat_its_reason_lists_and_none_otherwise() -> None:
    rounds, progress = [Round(1, "revise"), Round(2, "revise")], Progress.of([1, 2], [])
    fat = {"review": _review(_finding("fat"))}
    assert review_loop.recorded(rounds, 3, "revise", "still open", progress, output=fat)[2] == deferred_fat(fat["review"], None)
    bad = {"review": _review(_finding("correctness"))}
    assert review_loop.recorded(rounds, 3, "revise", "still open", progress, output=bad)[2] is None
    assert review_loop.recorded(rounds, 3, "approve", "fine", progress, output=fat)[2] is None


def test_a_cap_round_of_only_fat_is_approved_with_the_fat_in_its_reason() -> None:
    assert _at_the_cap({"review": _review(_finding("fat"))}) == (
        "approve",
        f"{FAT_LEFT}fat A8: a test per branch (src/a.py)",
    )


def test_a_cap_round_with_a_correctness_finding_is_quarantined() -> None:
    output = {"review": _review(_finding("fat"), _finding("correctness"))}
    assert _at_the_cap(output) == ("quarantine", f"{BUDGET_SPENT}: still open")


def test_a_correctness_objection_the_arbiter_dismissed_still_quarantines_at_the_cap() -> None:
    """`_asks` leaves a dismissed objection out of the revision, but `deferred_fat` counts every objection."""
    output = {
        "review": _review(_finding("fat")),
        "adversary": _adversary(_objection("correctness")),
        "arbitration": {"verdict": "revise", "sided_with": "reviewer", "reasoning": "the objection falls"},
    }
    assert _at_the_cap(output) == ("quarantine", f"{BUDGET_SPENT}: still open")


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
