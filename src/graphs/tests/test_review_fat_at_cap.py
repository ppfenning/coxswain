"""A cap round that asks only for fat or style approves and records what it deferred."""

from __future__ import annotations

from graphs.delivery import lifecycle_propose, lifecycle_review
from graphs.delivery.lifecycle_schemas import ADVERSARY_SCHEMA, REVIEW_SCHEMA
from graphs.delivery.review_fat import deferred_fat, deferred_fat_row
from runner import ScriptedRunner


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


def test_every_hand_built_finding_is_correctness() -> None:
    built = [
        lifecycle_review._review_harness_fault(),
        lifecycle_review._patch_truncated_review("cut off"),
        lifecycle_review._clean_critique("a hit"),
        lifecycle_review._handoff_critique({"complete": False, "missing": ["a run"], "brief": "b"})[0],
    ]
    assert [f["kind"] for review in built for f in review["findings"]] == ["correctness"] * 4
    assert deferred_fat(lifecycle_review._review_harness_fault(), None, None) is None


def test_all_fat_findings_defer_with_the_item_shape() -> None:
    assert deferred_fat(_review(_finding("fat"), _finding("style", "naming", "rename x", "src/b.py")), None, None) == [
        {"kind": "fat", "charter_principle": "A8", "detail": "a test per branch", "file": "src/a.py"},
        {"kind": "style", "charter_principle": "naming", "detail": "rename x", "file": "src/b.py"},
    ]


def test_a_fat_objection_defers_as_a_claim() -> None:
    assert deferred_fat(_review(_finding("fat")), _adversary(_objection("fat")), None) == [
        {"kind": "fat", "charter_principle": "A8", "detail": "a test per branch", "file": "src/a.py"},
        {"kind": "fat", "claim": "the helper is unused", "detail": "nothing calls it", "file": ""},
    ]


def test_one_correctness_or_goal_finding_blocks_deferral() -> None:
    assert deferred_fat(_review(_finding("fat"), _finding("correctness")), None, None) is None
    assert deferred_fat(_review(_finding("goal")), None, None) is None


def test_a_correctness_objection_blocks_deferral_when_the_findings_are_fat() -> None:
    assert deferred_fat(_review(_finding("fat")), _adversary(_objection("correctness")), None) is None


def test_an_empty_findings_list_never_defers() -> None:
    assert deferred_fat(_review(), None, None) is None
    assert deferred_fat(_review(), _adversary(), None) is None


def test_a_reject_never_defers() -> None:
    assert deferred_fat(_review(_finding("fat"), verdict="reject"), None, None) is None


def test_a_finding_without_a_kind_never_defers() -> None:
    assert deferred_fat(_review({"charter_principle": "A1", "detail": "d", "file": ""}), None, None) is None


def test_the_arbitration_does_not_change_the_answer() -> None:
    review = _review(_finding("fat"))
    arbitration = {"verdict": "approve", "sided_with": "neither", "reasoning": "r"}
    assert deferred_fat(review, None, arbitration) == deferred_fat(review, None, None) is not None
    assert deferred_fat(_review(_finding("goal")), None, arbitration) is None


def test_the_evidence_row_lists_each_deferred_finding() -> None:
    row = deferred_fat_row(deferred_fat(_review(_finding("fat"), _finding("style", "naming", "rename x", "")), None, None))
    assert row == {
        "check": "fat deferred at cap",
        "output": "fat A8: a test per branch (src/a.py); style naming: rename x",
    }


def _second(build_response: dict) -> dict:
    return {**build_response, "patch": "--- a/src/a.py\n+++ b/src/a.py\n-old line\n+a different fix\n+with its own test\n"}


def _cap_run(cartridge, plan_response, build_response, charter: list[dict], adversary: list[dict] | None = None):
    """Two rounds, `fix_attempts` 1: the second round is the cap round."""
    roles = {"plan": plan_response, "build": [build_response, _second(build_response)], "review_charter": charter}
    if adversary is not None:
        cartridge["policy"] = {"review_tier": {"tier2_surfaces": ["schema"]}}
        for role in ("review_adversary", "arbitrate"):
            cartridge["skills"][role] = f"acme-skills:{role}"
        roles["review_adversary"] = adversary
        roles["arbitrate"] = {"verdict": "revise", "sided_with": "neither", "reasoning": "still open"}
    return lifecycle_propose.run(
        {
            "run_id": "run-1",
            "date": "2026-12-01",
            "ticket": "TICKET-1",
            "cartridge": cartridge,
            "fix_attempts": 1,
            **({"surfaces": ["schema"]} if adversary is not None else {}),
        },
        ScriptedRunner(roles),
    )


def _stopped_at_the_cap(result: dict) -> None:
    assert result["proposals"] == []
    assert result["fix_loop"]["stopped"] == "attempts_exhausted"
    assert "deferred_fat" not in result["fix_loop"]


def test_a_cap_round_of_only_fat_approves_and_records_what_it_deferred(cartridge, plan_response, build_response) -> None:
    result = _cap_run(cartridge, plan_response, build_response, [_review(_finding("correctness")), _review(_finding("fat"))])
    assert [p["kind"] for p in result["proposals"]] == ["draft_pr_create"]
    assert result["fix_loop"]["stopped"] is None
    assert result["fix_loop"]["deferred_fat"] == [
        {"kind": "fat", "charter_principle": "A8", "detail": "a test per branch", "file": "src/a.py"}
    ]
    rows = {row["check"]: row["output"] for row in result["proposals"][0]["evidence"]}
    assert rows["fat deferred at cap"] == "fat A8: a test per branch (src/a.py)"


def test_a_cap_round_mixing_fat_and_correctness_stops_at_the_cap(cartridge, plan_response, build_response) -> None:
    result = _cap_run(
        cartridge, plan_response, build_response, [_review(_finding("fat")), _review(_finding("fat"), _finding("correctness"))]
    )
    _stopped_at_the_cap(result)


def test_a_cap_round_with_one_goal_finding_stops_at_the_cap(cartridge, plan_response, build_response) -> None:
    _stopped_at_the_cap(_cap_run(cartridge, plan_response, build_response, [_review(_finding("fat")), _review(_finding("goal"))]))


def test_a_cap_round_revise_with_no_findings_stops_at_the_cap(cartridge, plan_response, build_response) -> None:
    _stopped_at_the_cap(_cap_run(cartridge, plan_response, build_response, [_review(_finding("fat")), _review()]))


def test_a_correctness_objection_blocks_deferral_when_the_charter_findings_are_fat(
    cartridge, plan_response, build_response
) -> None:
    result = _cap_run(
        cartridge,
        plan_response,
        build_response,
        [_review(_finding("fat")), _review(_finding("fat"))],
        [_adversary(_objection("fat", "first claim")), _adversary(_objection("correctness", "second claim"))],
    )
    _stopped_at_the_cap(result)
