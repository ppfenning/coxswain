"""L6's pure core: the phase review loop's next step, its episodes, its budget, and the one revision task."""

from __future__ import annotations

from harness import review_loop
from harness.review_loop import APPROVED_FAILING, BUDGET_SPENT, FAT_LEFT, REOPENED, Progress, Round, Step


def _rounds(*verdicts: str) -> list[Round]:
    return [Round(i, v, f"why {i}") for i, v in enumerate(verdicts, start=1)]


def test_a_phase_with_no_round_smokes_then_reviews_round_one():
    assert review_loop.next([], Progress()) == Step("smoke", 1)
    assert review_loop.next([], Progress.of([], [1])) == Step("review", 1)


def test_the_loop_runs_smoke_review_revise_revision_smoke_review_to_approve():
    """The order inside the lane, one fact at a time, as the lane would learn each."""
    seen = []
    rounds: list[Round] = []
    revisions: set[int] = set()
    smoked: set[int] = set()
    answers = iter(["revise", "approve"])
    while (step := review_loop.next(rounds, Progress.of(revisions, smoked))).action != "finish":
        seen.append((step.action, step.round))
        if step.action == "smoke":
            smoked = {step.round}  # a new tip: only its own smoke counts
        elif step.action == "review":
            rounds.append(Round(step.round, next(answers)))
        else:
            revisions.add(step.round)
            smoked = set()
    assert seen == [("smoke", 1), ("review", 1), ("build_revision", 1), ("smoke", 2), ("review", 2)]
    assert step == Step("finish", 2, "approved")


def test_approve_and_quarantine_finish_with_the_quarantine_s_reason():
    assert review_loop.next(_rounds("approve"), Progress()) == Step("finish", 1, "approved")
    assert review_loop.next(_rounds("revise", "quarantine"), Progress.of([1], [])) == Step(
        "finish", 2, "quarantined", "why 2")


def test_a_revise_builds_its_revision_until_git_holds_it_then_the_next_round():
    assert review_loop.next(_rounds("revise"), Progress()) == Step("build_revision", 1)
    assert review_loop.next(_rounds("revise"), Progress.of([1], [])) == Step("smoke", 2)
    assert review_loop.next(_rounds("revise"), Progress.of([1], [2])) == Step("review", 2)


def test_a_third_revise_is_the_cap_and_finishes_quarantined_with_the_budget_spent():
    """Three rounds an episode: a revise in round three would need a fourth round, so it buys no revision."""
    assert review_loop.next(_rounds("revise", "revise"), Progress.of([1], [])) == Step("build_revision", 2)
    assert review_loop.next(_rounds("revise", "revise", "revise"), Progress.of([1, 2], [])) == Step(
        "finish", 3, "quarantined", BUDGET_SPENT)
    assert review_loop.next(_rounds("revise"), Progress(), cap=1) == Step("finish", 1, "quarantined", BUDGET_SPENT)


def test_the_money_running_out_stops_the_revisions_and_no_budget_means_none_is_counted():
    assert review_loop.next(_rounds("revise"), Progress(), spent=2.0, budget=2.0) == Step(
        "finish", 1, "quarantined", BUDGET_SPENT)
    assert review_loop.next(_rounds("revise"), Progress(), spent=1.99, budget=2.0) == Step("build_revision", 1)
    assert review_loop.next(_rounds("revise"), Progress(), spent=50.0, budget=0.0) == Step("build_revision", 1)


def test_a_budget_quarantine_with_no_round_saying_so_is_written_as_a_round_of_its_own():
    """A revise written while the budget bought its revision, whose revision then spent the rest: `next` finishes the
    phase quarantined, and the round that says so is the one past the last, so the worker reads a quarantine with its
    reason, not a revise to build again."""
    from harness import phase_pick

    rounds = _rounds("revise")
    step = review_loop.next(rounds, Progress(), spent=2.0, budget=2.0)
    assert step == Step("finish", 1, "quarantined", BUDGET_SPENT)
    closing = review_loop.unwritten(rounds, step)
    assert closing == Round(2, "quarantine", BUDGET_SPENT)
    after = [*rounds, closing]
    assert review_loop.next(after, Progress(), spent=2.0, budget=2.0) == Step("finish", 2, "quarantined", BUDGET_SPENT)
    assert review_loop.unwritten(after, review_loop.next(after, Progress())) is None  # written once
    verdict = phase_pick.lane_verdict(["t1"], ["t1"], (closing.number, closing.verdict), 1, smoke=None,
                                      reason=closing.reason)
    assert (verdict.outcome, verdict.reason) == ("quarantined", f"the phase review quarantined it in round 2: {BUDGET_SPENT}")


def test_a_finish_on_the_episode_s_own_verdict_and_every_other_step_need_no_round():
    assert review_loop.unwritten(_rounds("approve"), review_loop.next(_rounds("approve"), Progress())) is None
    assert review_loop.unwritten(_rounds("quarantine"), review_loop.next(_rounds("quarantine"), Progress())) is None
    assert review_loop.unwritten(_rounds("revise"), Step("build_revision", 1)) is None
    reopened = [*_rounds("revise"), Round(2, REOPENED), Round(3, "revise")]
    assert review_loop.unwritten(reopened, review_loop.next(reopened, Progress(), cap=1)) == Round(
        4, "quarantine", BUDGET_SPENT)


def test_a_reopened_phase_never_finishes_on_the_last_episode_s_approve():
    """(a) of L1's review: the chair's `reopened` row closes the episode; the next round is numbered after it."""
    old = [*_rounds("revise", "approve"), Round(3, REOPENED)]
    assert review_loop.episode(old) == ()
    assert review_loop.next(old, Progress.of([1], [])) == Step("smoke", 4)
    assert review_loop.next([*old, Round(4, "approve")], Progress()) == Step("finish", 4, "approved")


def test_a_reopened_episode_gets_its_own_three_rounds():
    old = [*_rounds("revise", "revise", "quarantine"), Round(4, REOPENED), Round(5, "revise")]
    assert [r.number for r in review_loop.episode(old)] == [5]
    assert review_loop.next(old, Progress.of([1, 2], [])) == Step("build_revision", 5)


def test_recorded_writes_a_revise_the_budget_cannot_buy_as_its_quarantine():
    rounds = _rounds("revise", "revise")
    assert review_loop.recorded(rounds, 3, "revise", "dup", Progress.of([1, 2], [3])) == (
        "quarantine", f"{BUDGET_SPENT}: dup", None)
    assert review_loop.recorded(rounds[:1], 2, "revise", "dup", Progress.of([1], [2])) == ("revise", "dup", None)
    assert review_loop.recorded(rounds, 3, "approve", "fine", Progress()) == ("approve", "fine", None)


def _output(*kinds: str, objection: str = "") -> dict:
    """A `phase-review` result whose reviewer found one finding of each kind, and the adversary one objection."""
    return {"review": {"verdict": "revise", "findings": [
                {"charter_principle": "A8", "detail": f"a {k} ask", "file": "t.py", "kind": k} for k in kinds]},
            "adversary": {"verdict": "revise", "objections": [{"claim": "c", "why_wrong": "w", "kind": objection}]
                          if objection else []}}


def test_recorded_approves_a_cap_round_that_asks_only_for_fat_and_style():
    rounds = _rounds("revise", "revise")
    assert review_loop.recorded(rounds, 3, "revise", "dup", Progress.of([1, 2], [3]), output=_output("fat", "style")) == (
        "approve", f"{BUDGET_SPENT}, only fat left: fat A8: a fat ask (t.py); style A8: a style ask (t.py)", [
            {"kind": "fat", "charter_principle": "A8", "detail": "a fat ask", "file": "t.py"},
            {"kind": "style", "charter_principle": "A8", "detail": "a style ask", "file": "t.py"}])


def test_recorded_quarantines_a_cap_round_with_any_other_ask():
    rounds, progress = _rounds("revise", "revise"), Progress.of([1, 2], [3])
    quarantine = ("quarantine", f"{BUDGET_SPENT}: dup", None)
    assert review_loop.recorded(rounds, 3, "revise", "dup", progress, output=_output("fat", "correctness")) == quarantine
    assert review_loop.recorded(rounds, 3, "revise", "dup", progress, output=_output("goal")) == quarantine
    assert review_loop.recorded(rounds, 3, "revise", "dup", progress, output=_output("fat", objection="correctness")) == quarantine
    assert review_loop.recorded(rounds, 3, "revise", "dup", progress, output=_output()) == quarantine
    assert review_loop.recorded(rounds, 3, "revise", "dup", progress) == quarantine


def _arbitrated(sided_with: str, review_verdict: str = "revise", *kinds: str, objection: str) -> dict:
    out = _output(*kinds, objection=objection)
    return {**out, "review": {**out["review"], "verdict": review_verdict},
            "arbitration": {"verdict": "revise", "sided_with": sided_with, "reasoning": "r"}}


def test_recorded_approves_a_cap_round_whose_correctness_objection_the_arbiter_dismissed():
    rounds, progress = _rounds("revise", "revise"), Progress.of([1, 2], [3])
    verdict, reason, left = review_loop.recorded(
        rounds, 3, "revise", "dup", progress, output=_arbitrated("reviewer", "revise", "fat", objection="correctness"))
    assert (verdict, reason) == ("approve", f"{FAT_LEFT}fat A8: a fat ask (t.py)")
    assert [item["kind"] for item in left] == ["fat"]


def test_recorded_quarantines_a_cap_round_whose_correctness_objection_the_arbiter_upheld():
    rounds, progress = _rounds("revise", "revise"), Progress.of([1, 2], [3])
    assert review_loop.recorded(
        rounds, 3, "revise", "dup", progress, output=_arbitrated("adversary", "revise", "fat", objection="correctness")
    ) == ("quarantine", f"{BUDGET_SPENT}: dup", None)


def test_recorded_approves_a_cap_round_whose_revise_comes_from_an_upheld_fat_objection_alone():
    rounds, progress = _rounds("revise", "revise"), Progress.of([1, 2], [3])
    assert review_loop.recorded(
        rounds, 3, "revise", "dup", progress, output=_arbitrated("adversary", "approve", objection="fat")
    ) == ("approve", f"{FAT_LEFT}fat c: w", [{"kind": "fat", "claim": "c", "detail": "w", "file": ""}])


def test_recorded_leaves_a_fat_only_round_below_the_cap_a_revise():
    assert review_loop.recorded(_rounds("revise"), 2, "revise", "dup", Progress.of([1], [2]), output=_output("fat")) == (
        "revise", "dup", None)


def test_recorded_writes_an_approve_over_a_failed_smoke_as_a_quarantine_and_leaves_the_rest():
    assert review_loop.recorded([], 1, "approve", "fine", Progress(), smoke_failed=True) == (
        "quarantine", f"{APPROVED_FAILING}: fine", None)
    assert review_loop.recorded([], 1, "approve", "", Progress(), smoke_failed=True) == (
        "quarantine", APPROVED_FAILING, None)
    assert review_loop.recorded([], 1, "approve", "fine", Progress(), smoke_failed=False) == ("approve", "fine", None)
    assert review_loop.recorded([], 1, "revise", "fix", Progress(), smoke_failed=True) == ("revise", "fix", None)
    assert review_loop.recorded([], 1, "quarantine", "no", Progress(), smoke_failed=True) == ("quarantine", "no", None)
    rounds = _rounds("revise", "revise")
    assert review_loop.recorded(rounds, 3, "revise", "dup", Progress.of([1, 2], [3]), smoke_failed=True) == (
        "quarantine", f"{BUDGET_SPENT}: dup", None)


def test_a_fat_only_revise_at_the_cap_is_not_approved_while_the_smoke_failed():
    rounds = _rounds("revise", "revise")
    assert review_loop.recorded(rounds, 3, "revise", "dup", Progress.of([1, 2], [3]), output=_output("fat"),
                                smoke_failed=True) == ("quarantine", f"{BUDGET_SPENT}: dup", None)


def test_rounds_of_reads_store_rows_in_round_order():
    rows = [{"round": 2, "verdict": "approve", "reason": "", "revision_json": {}, "cost_usd": 0.5},
            {"round": 1, "verdict": "revise", "reason": "dup", "revision_json": {"id": "p1-rev-1"}, "cost_usd": 1}]
    assert review_loop.rounds_of(rows) == (Round(1, "revise", "dup", {"id": "p1-rev-1"}, 1.0),
                                           Round(2, "approve", "", {}, 0.5))


def test_the_revision_task_carries_what_the_reviewers_asked_and_the_phase_goal():
    output = {
        "phase": "p1", "goal": "Ship  three notes.", "reason": "a helper is duplicated",
        "review": {"verdict": "revise", "rationale": "fat", "findings": [
            {"charter_principle": "no fat", "detail": "lib/copy.py duplicates lib/helper.py", "file": "lib/copy.py"},
            {"charter_principle": "", "detail": "  ", "file": "x"}]},
        "adversary": {"verdict": "revise", "objections": [{"claim": "it is used", "why_wrong": "nothing imports it"}],
                      "strongest_objection": "dead"},
        "arbitration": {"verdict": "revise", "sided_with": "adversary", "reasoning": "dead"},
    }
    task = review_loop.revision_task(1, output)
    assert {k: task[k] for k in ("id", "phase", "kind", "round", "needs", "surfaces", "state")} == {
        "id": "p1-rev-1", "phase": "p1", "kind": "revision", "round": 1, "needs": [], "surfaces": [],
        "state": "ready"}
    body = str(task["body"])
    assert "Review round 1 of phase p1" in body and "The phase's goal: Ship three notes." in body
    assert "- lib/copy.py: lib/copy.py duplicates lib/helper.py [no fat]" in body
    assert "- it is used: nothing imports it" in body
    assert "- x:" not in body  # a finding with nothing in it asks for nothing


def test_the_revision_task_leaves_out_the_adversary_the_arbiter_overruled_and_falls_back_to_the_reason():
    output = {"phase": "p2", "reason": "trim it", "review": {"findings": []},
              "adversary": {"verdict": "revise", "objections": [{"claim": "c", "why_wrong": "w"}]},
              "arbitration": {"verdict": "revise", "sided_with": "charter", "reasoning": "r"}}
    body = str(review_loop.revision_task(2, output)["body"])
    assert "- trim it" in body and "- c: w" not in body
    assert review_loop.revision_task(2, output)["id"] == review_loop.revision_id("p2", 2) == "p2-rev-2"


def test_a_revision_task_stores_the_asks_it_was_written_from_as_ordered_edits():
    output = {"phase": "p1", "goal": "Ship.", "review": {"findings": [
        {"charter_principle": "no fat", "detail": "drop the copy\n- and its test", "file": "lib/copy.py"},
        {"charter_principle": "", "detail": "- add a test", "file": ""}]},
        "adversary": {"verdict": "revise", "objections": [{"claim": "it is used", "why_wrong": "nothing imports it"}]}}
    task = review_loop.revision_task(1, output)
    assert task["ordered"] == ["lib/copy.py: drop the copy - and its test [no fat]", "(no file): - add a test",
                               "it is used: nothing imports it"]
    assert review_loop.ordered_of(task) == task["ordered"]


def test_a_revision_task_with_no_asks_orders_its_fallback_reason():
    assert review_loop.revision_task(1, {"phase": "p1", "reason": "trim it"})["ordered"] == ["trim it"]


def test_the_ordered_edits_of_a_stored_row_are_read_from_its_revision_json_and_none_from_an_old_one():
    row = {"round": 1, "verdict": "revise", "reason": "dup",
           "revision_json": {"id": "p1-rev-1", "body": "Change exactly this:\n- lib/a.py: drop it",
                             "ordered": ["lib/a.py: drop it"]}}
    assert review_loop.ordered_of(review_loop.rounds_of([row])[0].revision) == ["lib/a.py: drop it"]
    assert review_loop.ordered_of({"body": "Change exactly this:\n- lib/a.py: drop it"}) == []
    assert review_loop.ordered_of({}) == []


def test_a_revision_declares_no_surfaces_so_its_checkpoint_never_stops_it_for_another_file():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    output = {"phase": "p1", "reason": "add the smoke case",
              "review": {"verdict": "revise", "findings": [{"detail": "no smoke case", "file": "src/app.py"}]}}
    task = review_loop.revision_task(1, output)
    assert task["surfaces"] == []
    assert _files_outside_surfaces(["src/app.py", "src/other.py", "smoke/test_app.py"], task["surfaces"]) == []
