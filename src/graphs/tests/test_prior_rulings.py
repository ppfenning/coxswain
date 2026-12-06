"""Review rounds carry what earlier rounds ordered, and the rule that keeps it standing."""

from __future__ import annotations

from graphs.delivery import lifecycle_propose
from graphs.delivery.prior_rulings import OVERRULE_RULE, Ruling, ordered_edits, prior_rulings_block, with_ruling
from runner import ScriptedRunner

FINDING_A = {"charter_principle": "A3", "detail": "add a refused-write test", "file": "tests/test_a.py"}
FINDING_B = {"charter_principle": "A1", "detail": "move the parse into the pure core", "file": "src/a.py"}
REVISE_A = {"verdict": "revise", "findings": [FINDING_A], "rationale": "a test is missing"}
REVISE_B = {"verdict": "revise", "findings": [FINDING_B], "rationale": "the parse is in the edge"}
APPROVE = {"verdict": "approve", "findings": [], "rationale": "matches the charter"}


def test_an_approve_orders_no_edits() -> None:
    assert ordered_edits(APPROVE, None, None, "approve") == []


def test_a_revise_orders_one_file_and_detail_per_finding() -> None:
    assert ordered_edits(REVISE_A, None, None, "revise") == ["tests/test_a.py: add a refused-write test"]


def test_a_finding_without_a_file_orders_its_detail_alone() -> None:
    review = {"verdict": "revise", "findings": [{"charter_principle": "clean check", "detail": "drop the literal", "file": ""}]}
    assert ordered_edits(review, None, None, "revise") == ["drop the literal"]


def test_an_arbitration_decision_adds_its_reasoning_after_the_findings() -> None:
    arbitration = {"verdict": "revise", "sided_with": "adversary", "reasoning": "the objection holds"}
    assert ordered_edits(REVISE_A, None, arbitration, "revise") == [
        "tests/test_a.py: add a refused-write test",
        "the objection holds",
    ]


def test_a_skipped_arbitration_adds_nothing() -> None:
    assert ordered_edits(REVISE_A, None, "skipped", "revise") == ["tests/test_a.py: add a refused-write test"]


def test_no_rulings_make_an_empty_block() -> None:
    assert prior_rulings_block(()) == ""


def test_two_rulings_make_two_lines_then_the_rule() -> None:
    rulings = (Ruling(1, "revise", ("a.py: one", "two")), Ruling(2, "revise", ("b.py: three",)))
    assert prior_rulings_block(rulings) == (
        "round 1 (revise) ordered: a.py: one; two\n"
        "round 2 (revise) ordered: b.py: three\n"
        "An edit an earlier round ordered is not fat, scope creep or unneeded unless this round "
        "explicitly overrules it, naming the round and why."
    )


def test_adding_a_ruling_builds_a_new_tuple_and_leaves_the_old_one() -> None:
    before = (Ruling(1, "revise", ("x",)),)
    after = with_ruling(before, 2, REVISE_B, None, None, "revise")
    assert before == (Ruling(1, "revise", ("x",)),)
    assert after == (Ruling(1, "revise", ("x",)), Ruling(2, "revise", ("src/a.py: move the parse into the pure core",)))


def test_an_approve_adds_no_ruling() -> None:
    before = (Ruling(1, "revise", ("x",)),)
    assert with_ruling(before, 2, APPROVE, None, None, "approve") == before


def _patch(change: str) -> str:
    return f"--- a/src/a.py\n+++ b/src/a.py\n-old line\n+{change}\n+{change[::-1]}\n"


def test_a_third_review_round_is_shown_the_first_two_rulings_and_the_first_is_not(
    cartridge, plan_response, build_response
) -> None:
    builds = [
        {**build_response, "patch": _patch("alpha beta gamma delta")},
        {**build_response, "patch": _patch("one two three four five six")},
        {**build_response, "patch": _patch("completely different third approach")},
    ]
    scripted = ScriptedRunner(
        {"plan": plan_response, "build": builds, "review_charter": [REVISE_A, REVISE_B, APPROVE]}
    )
    result = lifecycle_propose.run(
        {"run_id": "run-1", "date": "2026-12-06", "ticket": "TICKET-1", "cartridge": cartridge}, scripted
    )

    assert [(r["attempt"], r["source"], r["verdict"]) for r in result["fix_loop"]["rounds"]] == [
        (1, "review", "revise"),
        (2, "review", "revise"),
        (3, "review", "approve"),
    ]
    prompts = [c["prompt"] for c in scripted.calls if c["role"] == "review_charter"]
    assert len(prompts) == 3
    assert "ordered:" not in prompts[0]
    assert OVERRULE_RULE not in prompts[0]
    assert "round 1 (revise) ordered: tests/test_a.py: add a refused-write test" in prompts[1]
    assert "round 2" not in prompts[1]
    assert "round 1 (revise) ordered: tests/test_a.py: add a refused-write test" in prompts[2]
    assert "round 2 (revise) ordered: src/a.py: move the parse into the pure core" in prompts[2]
    assert OVERRULE_RULE in prompts[2]
