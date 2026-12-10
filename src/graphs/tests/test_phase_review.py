"""phase-review: one review round of a phase branch, its smoke as evidence, its verdict the phase's."""

from __future__ import annotations

from graphs.delivery import phase_review
from graphs.delivery.prior_rulings import OVERRULE_RULE
from harness.rulings import review_rulings
from runner import ScriptedRunner
from runner.protocol import RunnerError

PATCH = (
    "diff --git a/lib/helper.py b/lib/helper.py\nnew file mode 100644\n--- /dev/null\n+++ b/lib/helper.py\n"
    "@@ -0,0 +1 @@\n+def helper(): ...\n"
    "diff --git a/lib/copy.py b/lib/copy.py\nnew file mode 100644\n--- /dev/null\n+++ b/lib/copy.py\n"
    "@@ -0,0 +1 @@\n+def helper(): ...\n"
)
SMOKE = {"verdict": "passed", "checks": [{"name": "smoke", "cmd": "pytest -q smoke", "passed": True, "exit_code": 0}]}
REVISE = {"verdict": "revise", "rationale": "a helper is written twice",
          "findings": [{"charter_principle": "no fat", "detail": "lib/copy.py repeats lib/helper.py", "file": "lib/copy.py"}]}
APPROVE = {"verdict": "approve", "findings": [], "rationale": "the goal is met and nothing is spare"}
REJECT = {"verdict": "reject", "findings": [], "rationale": "nothing reaches the notes: the goal is missed"}
ADVERSARY_REVISES = {"verdict": "revise", "objections": [{"claim": "c", "why_wrong": "w"}], "strongest_objection": "dead code"}
ARBITER_REVISES = {"verdict": "revise", "sided_with": "adversary", "reasoning": "the copy is dead"}


def args(cartridge, *roles: str, **overrides) -> dict:
    cartridge["skills"].update({role: f"acme-skills:{role}" for role in roles})
    return {"run_id": "ship.p1-1:p1-review-2", "date": "2026-11-20", "initiative": "ship", "phase": "p1", "round": 2,
            "goal": "Ship three notes.", "tasks": ["t1", "t2"], "patch": PATCH, "smoke": SMOKE, "cartridge": cartridge,
            "previous": [{"round": 1, "verdict": "revise", "reason": "trim it"}], **overrides}


def test_the_phase_reviewer_gets_the_goal_the_two_questions_the_diff_and_the_smoke(cartridge) -> None:
    scripted = ScriptedRunner({"review_phase@p1-review-2": APPROVE})
    result = phase_review.run(args(cartridge, "review_phase"), scripted)

    assert (result["verdict"], result["reviewer"], result["round"], result["harness_fault"]) == (
        "approve", "review_phase", 2, "")
    assert [c["role"] for c in scripted.calls] == ["review_phase"]  # no adversary bound: the reviewer alone
    prompt = scripted.calls[0]["prompt"]
    assert "THE PHASE'S GOAL, which is what you are judging against:\nShip three notes." in prompt
    assert "Does the phase meet its goal?" in prompt and "Does it carry fat?" in prompt
    assert "Round 1 said revise: trim it" in prompt and "+++ b/lib/copy.py" in prompt
    assert "$ pytest -q smoke\npassed (exit 0)" in prompt


def test_the_phase_reviewer_is_shown_what_an_earlier_round_ordered_and_the_rule_that_keeps_it(cartridge) -> None:
    previous = [{"round": 1, "verdict": "revise", "reason": "trim it", "ordered": ["lib/copy.py: drop the copy"]}]
    scripted = ScriptedRunner({"review_phase": APPROVE})
    phase_review.run(args(cartridge, "review_phase", previous=previous), scripted)
    prompt = scripted.calls[0]["prompt"]
    assert "round 1 ordered: lib/copy.py: drop the copy" in prompt and OVERRULE_RULE in prompt


def test_a_revise_phase_s_review_prompt_carries_the_initiative_round_s_edits_and_an_operator_ruling(cartridge) -> None:
    rounds = [{"round": 7, "revision": {"ordered": ["drop the merge-stage refund"]}}]
    tasks = [{"body": "Built it.\nOperator ruling: files outside the goal stay byte-equal to main."}]
    block = review_rulings("revise-4", False, rounds, tasks)
    scripted = ScriptedRunner({"review_phase": APPROVE})
    phase_review.run(args(cartridge, "review_phase", phase="revise-4", rulings=block), scripted)
    prompt = scripted.calls[0]["prompt"]
    assert "initiative round 7 ordered: drop the merge-stage refund" in prompt
    assert "Operator ruling: files outside the goal stay byte-equal to main." in prompt
    assert prompt.count(OVERRULE_RULE) == 1


def test_a_revise_phase_with_rounds_of_its_own_and_a_ruling_block_states_the_rule_once(cartridge) -> None:
    previous = [{"round": 1, "verdict": "revise", "reason": "trim it", "ordered": ["lib/copy.py: drop the copy"]}]
    block = review_rulings("revise-4", False, [], [{"body": "Operator ruling: keep the refund out."}])
    scripted = ScriptedRunner({"review_phase": APPROVE})
    phase_review.run(args(cartridge, "review_phase", phase="revise-4", previous=previous, rulings=block), scripted)
    prompt = scripted.calls[0]["prompt"]
    assert "round 1 ordered: lib/copy.py: drop the copy" in prompt and prompt.count(OVERRULE_RULE) == 1


def test_the_initiative_review_prompt_carries_an_operator_ruling(cartridge) -> None:
    block = review_rulings("", True, [], [{"body": "Operator ruling: keep the refund out."}])
    scripted = ScriptedRunner({"review_phase": APPROVE})
    phase_review.run(args(cartridge, "review_phase", scope="initiative", rulings=block), scripted)
    assert "Operator ruling: keep the refund out." in scripted.calls[0]["prompt"]


def test_a_phase_whose_earlier_rounds_ordered_nothing_gets_no_rule(cartridge) -> None:
    scripted = ScriptedRunner({"review_phase": APPROVE})
    phase_review.run(args(cartridge, "review_phase"), scripted)
    assert "ordered:" not in scripted.calls[0]["prompt"] and OVERRULE_RULE not in scripted.calls[0]["prompt"]


def test_without_a_phase_reviewer_the_charter_reviewer_takes_the_seat(cartridge) -> None:
    scripted = ScriptedRunner({"review_charter": REVISE})
    result = phase_review.run(args(cartridge, "review_charter"), scripted)
    assert (result["verdict"], result["reviewer"], result["reason"]) == ("revise", "review_charter", "a helper is written twice")
    assert result["review"]["findings"][0]["file"] == "lib/copy.py"


def test_a_phase_is_reviewed_by_the_adversary_and_the_arbiter_whatever_its_size(cartridge) -> None:
    scripted = ScriptedRunner({"review_phase": APPROVE, "review_adversary": ADVERSARY_REVISES, "arbitrate": ARBITER_REVISES})
    result = phase_review.run(args(cartridge, "review_phase", "review_adversary", "arbitrate"), scripted)
    assert [c["role"] for c in scripted.calls] == ["review_phase", "review_adversary", "arbitrate"]
    assert (result["verdict"], result["reason"], result["review_tier"]) == ("revise", "the copy is dead", 1)


def test_a_reject_quarantines_the_phase_with_the_reviewer_s_reason(cartridge) -> None:
    result = phase_review.run(args(cartridge, "review_phase"), ScriptedRunner({"review_phase": REJECT}))
    assert (result["verdict"], result["reason"]) == ("quarantine", "nothing reaches the notes: the goal is missed")


def test_a_branch_with_no_change_is_quarantined_without_asking_anyone(cartridge) -> None:
    scripted = ScriptedRunner({})
    result = phase_review.run(args(cartridge, "review_phase", patch=""), scripted)
    assert (result["verdict"], result["reason"], scripted.calls) == (
        "quarantine", "the phase branch holds no change against its base", [])


def test_a_reviewer_that_fails_or_abstains_decides_nothing(cartridge) -> None:
    failed = phase_review.run(args(cartridge, "review_phase"), ScriptedRunner({"review_phase": RunnerError("down")}))
    assert failed["verdict"] == "" and "review_phase" in failed["harness_fault"]
    placeholder = {"verdict": "revise", "findings": [], "rationale": ""}
    abstained = phase_review.run(args(cartridge, "review_phase"), ScriptedRunner({"review_phase": placeholder}))
    assert abstained["verdict"] == "" and "placeholder" in abstained["harness_fault"]


FAILING_SMOKE = {"verdict": "failed", "checks": [
    {"name": "unit", "cmd": "pytest -q smoke", "passed": False, "exit_code": 1, "outcome": "2 failed",
     "failed": ["smoke/test_a.py::test_one", "smoke/test_b.py::test_two"],
     "output_tail": "collected 9 items\nFAILED smoke/test_a.py::test_one\nFAILED smoke/test_b.py::test_two"},
    {"name": "retry", "cmd": "pytest -q smoke/slow", "passed": True, "exit_code": 0,
     "flaky": ["smoke/test_slow.py::test_race"]},
    {"name": "lint", "cmd": "ruff check", "passed": True, "exit_code": 0},
]}


def test_a_failing_check_names_its_failing_tests_and_a_flaky_one_is_not_a_failure() -> None:
    assert phase_review._smoke_rows(FAILING_SMOKE) == [
        {"source": "harness_verify", "command": "pytest -q smoke",
         "output": "failed (exit 1): 2 failed\nfailing tests:\nsmoke/test_a.py::test_one\nsmoke/test_b.py::test_two\n"
                   "output tail:\ncollected 9 items\nFAILED smoke/test_a.py::test_one\nFAILED smoke/test_b.py::test_two"},
        {"source": "harness_verify", "command": "pytest -q smoke/slow",
         "output": "passed (exit 0)\nflaky (passed on re-run, not a failure): smoke/test_slow.py::test_race"},
        {"source": "harness_verify", "command": "ruff check", "output": "passed (exit 0)"},
    ]


def test_one_check_stays_under_the_cap_and_keeps_the_end_of_its_output() -> None:
    smoke = {"checks": [{"cmd": "pytest", "passed": False, "exit_code": 1, "outcome": "x" * 900,
                         "failed": [f"smoke/test_{n}.py::test_case_with_a_long_name" for n in range(100)],
                         "output_tail": [f"line {n} " + "y" * 200 for n in range(50)]}]}
    (row,) = phase_review._smoke_rows(smoke)
    assert len(row["output"]) <= 1500
    assert row["output"].endswith("line 49 " + "y" * 200) and "line 0 " not in row["output"]


def test_a_named_smoke_check_reaches_the_review_with_its_counts_and_a_failed_ones_tail() -> None:
    passed = {"name": "named-smoke", "cmd": "python -m pytest smoke/test_host_a.py", "passed": True, "exit_code": 0,
              "outcome": "passed", "counts": {"passed": 13, "skipped": 0}}
    failed = {"name": "named-smoke", "cmd": "python -m pytest smoke/test_host_b.py", "passed": False, "exit_code": 1,
              "outcome": "failed", "output_tail": "E   assert False\n1 failed in 0.1s"}
    rows = phase_review._smoke_rows({"verdict": "failed", "checks": [passed, failed]})
    assert rows[0]["output"] == "passed (exit 0): passed: 13 passed"
    assert rows[1]["output"] == "failed (exit 1): failed\noutput tail:\nE   assert False\n1 failed in 0.1s"


ROWS = [{"path": "smoke/test_a.py", "status": "passed", "failing_ids": [], "source": "suite"},
        {"path": "smoke/test_b.py", "status": "failed", "failing_ids": ["smoke/test_b.py::test_one"], "source": "lane-run"},
        {"path": "smoke/test_c.py", "status": "skipped", "failing_ids": [], "source": "not-run"}]


def test_the_ticket_paragraph_names_each_file_that_ran_with_its_row_and_is_empty_without_rows() -> None:
    assert phase_review._smoke_rows_paragraph(ROWS[:2]) == [
        "Smoke rows the lane holds at this tip, one per smoke file the initiative adds or changes that ran (a file "
        "listed here has a row; a review that asks only for its row is wrong):\n"
        "- smoke/test_a.py: passed (suite)\n"
        "- smoke/test_b.py: failed (lane-run), failing: smoke/test_b.py::test_one"]
    assert phase_review._smoke_rows_paragraph([]) == []


def test_a_file_the_lane_never_ran_is_named_as_not_run_and_not_listed_as_having_a_row() -> None:
    assert phase_review._smoke_rows_paragraph(ROWS[2:]) == [
        "Smoke files the initiative adds or changes that the lane has not run at this tip, so they have no row: "
        "smoke/test_c.py. A review that needs their evidence asks for a lane rerun of exactly these files."]


def test_the_initiative_reviewer_sees_the_rows_that_ran_and_is_told_to_ask_for_a_rerun_of_the_one_that_did_not(cartridge) -> None:
    scripted = ScriptedRunner({"review_phase": APPROVE})
    phase_review.run(args(cartridge, "review_phase", scope="initiative", smoke_rows=ROWS), scripted)
    prompt = scripted.calls[0]["prompt"]
    assert "- smoke/test_a.py: passed (suite)" in prompt
    assert "- smoke/test_b.py: failed (lane-run), failing: smoke/test_b.py::test_one" in prompt
    assert "smoke/test_c.py: skipped" not in prompt and "smoke/test_c.py at the tip" not in prompt
    assert "has not run at this tip, so they have no row: smoke/test_c.py." in prompt
