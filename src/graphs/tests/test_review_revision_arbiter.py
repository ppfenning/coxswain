"""The revision task built from the arbiter's own `Revision tasks:` section, and unchanged without one."""

from __future__ import annotations

from harness import review_loop

EDIT_A = "at line 207, set pr_ref to None when the stacks predicate is true"
EDIT_B = "make the held case reach hold_reason"
SECTION = ("Revision tasks:\n"
           f"- src/graphs/harness/epic_phase.py: {EDIT_A}\n"
           f"- smoke/test_stacked_phase_prs.py: {EDIT_B}\n")


def _output(reason: str) -> dict[str, object]:
    return {"phase": "p1", "goal": "Ship it.", "reason": reason,
            "review": {"verdict": "revise", "findings": [
                {"charter_principle": "", "detail": "No other change is requested", "file": "lib/x.py"}]},
            "arbitration": {"verdict": "revise", "sided_with": "charter", "reasoning": "r"}}


def test_the_arbiters_tasks_alone_make_the_asks_and_their_files_the_surfaces():
    task = review_loop.revision_task(1, _output("Held case is wrong.\n\n" + SECTION))
    assert task["ordered"] == [f"src/graphs/harness/epic_phase.py: {EDIT_A}",
                               f"smoke/test_stacked_phase_prs.py: {EDIT_B}"]
    assert task["surfaces"] == ["src/graphs/harness/epic_phase.py", "smoke/test_stacked_phase_prs.py"]
    body = str(task["body"])
    assert f"- src/graphs/harness/epic_phase.py: {EDIT_A}" in body and f"- smoke/test_stacked_phase_prs.py: {EDIT_B}" in body
    assert "No other change is requested" not in body
    assert review_loop.ordered_of(task) == task["ordered"]


def test_a_reason_with_no_tasks_section_builds_the_revision_from_the_reviewers_as_before():
    task = review_loop.revision_task(1, _output("Held case is wrong."))
    assert task["surfaces"] == []
    assert task["ordered"] == ["lib/x.py: No other change is requested"]
    assert "- lib/x.py: No other change is requested" in str(task["body"])


def test_a_lane_item_with_no_path_is_kept_as_an_ask_and_adds_no_surface():
    task = review_loop.revision_task(1, _output(SECTION + "- Lane: rerun the phase smoke\n"))
    assert task["ordered"][-1] == "Lane: rerun the phase smoke"
    assert task["surfaces"] == ["src/graphs/harness/epic_phase.py", "smoke/test_stacked_phase_prs.py"]
    only = review_loop.revision_task(1, _output("Revision tasks:\n- Lane: rerun the phase smoke"))
    assert only["ordered"] == ["Lane: rerun the phase smoke"] and only["surfaces"] == []
    assert "No other change is requested" not in str(only["body"])


def test_the_path_is_the_token_before_the_first_colon_holding_a_slash_or_a_suffix():
    reason = ("why\nRevision tasks:\n- a/b: dir edit\n- setup.cfg: suffix edit\n- fix the thing: not a path\n"
              "- Lane: x\n- src/a.py: one\n- src/a.py: two\n\nnot a task\n- late: ignored")
    assert review_loop.arbiter_tasks(reason) == [
        ("a/b", "dir edit"), ("setup.cfg", "suffix edit"), (None, "fix the thing: not a path"), (None, "Lane: x"),
        ("src/a.py", "one"), ("src/a.py", "two")]
    assert review_loop._surfaces_of(review_loop.arbiter_tasks(reason)) == ["a/b", "setup.cfg", "src/a.py"]
    assert review_loop.arbiter_tasks("no section here") == []


def test_the_arbitrations_own_reasoning_is_read_when_the_round_reason_has_no_tasks():
    output = {**_output("short"), "arbitration": {"verdict": "revise", "reasoning": SECTION}}
    assert review_loop.revision_task(1, output)["surfaces"] == [
        "src/graphs/harness/epic_phase.py", "smoke/test_stacked_phase_prs.py"]
