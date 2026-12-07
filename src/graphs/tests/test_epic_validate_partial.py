"""A phase is validated only when it is finished: no open task outside the run."""

from __future__ import annotations

from graphs.delivery import phase_review
from graphs.delivery.prior_rulings import OVERRULE_RULE
from harness import initiative_review, phase_lane
from harness.epic import open_in_phase
from harness.rulings import review_rulings
from runner import ScriptedRunner
from tests.test_epic_driver import cart, drive, initiative, new_file_patch, repo  # noqa: F401

PATCH = "diff --git a/lib/a.py b/lib/a.py\nnew file mode 100644\n--- /dev/null\n+++ b/lib/a.py\n@@ -0,0 +1 @@\n+x = 1\n"
APPROVE = {"verdict": "approve", "findings": [], "rationale": "the goal is met and nothing is spare"}


def test_open_in_phase_names_only_the_open_ids_of_that_phase_outside_the_run() -> None:
    items = [
        {"id": "a", "phase": "p1", "state": "ready"},
        {"id": "b", "phase": "p1", "state": "done"},
        {"id": "c", "phase": "p1", "state": "dropped"},
        {"id": "d", "phase": "p1", "state": "approved"},
        {"id": "e", "phase": "p1", "state": "todo"},
        {"id": "f", "phase": "p2", "state": "ready"},
    ]
    assert open_in_phase(items, "p1", {"a"}, "task") == ["d", "e"]


def _validate_calls(runner) -> list[dict]:
    return [c for c in runner.calls if c["role"] == "validate_phase"]


def test_a_phase_with_an_open_sibling_makes_no_validate_call_and_records_the_skip(repo, cart, tmp_path) -> None:  # noqa: F811
    work = initiative(two_phases=False)
    work["items"][1].update(state="todo", needs=["t9-missing"])
    result, runner = drive(repo, cart, tmp_path, work=work, patches={"t1-probe": new_file_patch("t1-probe.txt")})

    assert _validate_calls(runner) == []
    record = result["phases"][0]
    assert record["phase_verdict"] == {
        "goal_met": False,
        "skipped": "phase not finished: 1 open task(s): t2-bench",
    }
    assert record["status"] == "partial"


def test_a_finished_phase_still_makes_its_validate_call(repo, cart, tmp_path) -> None:  # noqa: F811
    result, runner = drive(repo, cart, tmp_path, work=initiative(two_phases=False))

    assert len(_validate_calls(runner)) == 1
    assert result["phases"][0]["phase_verdict"]["goal_met"] is True


def _initiative_review_prompt(cartridge: dict, tasks: list[dict]) -> str:
    """The prompt the stub runner receives for an initiative review round over `tasks`: the arguments `phase_lane`
    builds for the initiative's own claim, run through the `phase-review` graph."""
    cartridge["skills"].update({"review_phase": "acme-skills:review_phase"})
    claim = phase_lane.LaneClaim("ship", initiative_review.QUEUE_PHASE, "w1", 3)
    block = review_rulings(claim.phase, True, [], phase_lane.initiative_tasks(tasks))
    args = phase_lane.review_args("ship.run", "2026-11-20", cartridge, claim, 1, "Ship notes.", ["t1: Add t1"], PATCH, {}, (), block)
    scripted = ScriptedRunner({"review_phase": APPROVE})
    phase_review.run(args, scripted)
    return scripted.calls[0]["prompt"]


def test_an_initiative_review_prompt_carries_a_task_s_operator_ruling_line_and_the_rule(cartridge) -> None:
    tasks = [
        {"id": "t1", "phase": "p1", "state": "done", "body": "Built it.\nOperator ruling: keep the shim removed."},
        {"id": "t2", "phase": "p2", "state": "done", "body": "Operator note: nothing here."},
    ]
    prompt = _initiative_review_prompt(cartridge, tasks)
    assert "Operator ruling: keep the shim removed." in prompt
    assert "Operator note: nothing here." not in prompt
    assert prompt.count(OVERRULE_RULE) == 1


def test_an_initiative_review_prompt_with_no_operator_ruling_is_the_prompt_it_was(cartridge) -> None:
    noted = [{"id": "t1", "phase": "p1", "state": "done", "body": "Built it.\nOperator note: nothing here."}]
    bare = [{"id": "t1", "phase": "p1", "state": "done", "body": "Built it."}]
    prompt = _initiative_review_prompt(cartridge, noted)
    assert prompt == _initiative_review_prompt(cartridge, bare)
    assert "RULINGS ALREADY MADE" not in prompt and OVERRULE_RULE not in prompt
