"""The revision task built from the arbiter's own `Revision tasks:` section, and unchanged without one.

The inputs are what the `phase-review` graph produces: the arbitration keeps its raw multi-line `reasoning`, and the
round's `reason` is that reasoning flattened to one line."""

from __future__ import annotations

from graphs.delivery import phase_review
from harness import review_loop

EDIT_A = "at line 207, set pr_ref to None when the stacks predicate is true"
EDIT_B = "make the held case reach hold_reason"
SECTION = ("Revision tasks:\n"
           f"- src/graphs/harness/epic_phase.py: {EDIT_A}\n"
           f"- smoke/test_stacked_phase_prs.py: {EDIT_B}\n")
FILE_A = "src/graphs/harness/epic_phase.py"
FILE_B = "smoke/test_stacked_phase_prs.py"
REVIEW = {"verdict": "revise", "findings": [
    {"charter_principle": "", "detail": "No other change is requested", "file": "lib/x.py"}]}


def _output(reasoning: str) -> dict[str, object]:
    """The graph's own result for an arbiter that decided with `reasoning`."""
    arbitration = {"verdict": "revise", "sided_with": "charter", "reasoning": reasoning}
    reason = phase_review._reason("revise", REVIEW, None, arbitration)
    return {**phase_review._result({"run_id": "r", "date": "d", "phase": "p1", "goal": "Ship it."}, "revise", reason,
                                   review=REVIEW, arbitration=arbitration)}


def test_the_arbiters_tasks_alone_make_the_asks_and_their_files_the_surfaces():
    output = _output("Held case is wrong.\n\n" + SECTION)
    assert "\n" not in str(output["reason"])
    task = review_loop.revision_task(1, output)
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}"]
    assert task["surfaces"] == [FILE_A, FILE_B]
    body = str(task["body"])
    assert f"- {FILE_A}: {EDIT_A}" in body and f"- {FILE_B}: {EDIT_B}" in body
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
    assert task["surfaces"] == [FILE_A, FILE_B]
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


def test_markdown_around_the_path_is_not_part_of_the_surface():
    assert review_loop._task_of("`src/x.py`: edit `y` too") == ("src/x.py", "edit `y` too")
    assert review_loop._task_of("**src/x.py**: edit") == ("src/x.py", "edit")
    assert review_loop._task_of("src/__init__.py: edit") == ("src/__init__.py", "edit")
    section = "Revision tasks:\n- `src/x.py`: one\n- **docs/y.md**: two\n"
    assert review_loop._surfaces_of(review_loop.arbiter_tasks(section)) == ["src/x.py", "docs/y.md"]


def test_the_raw_reasoning_is_read_though_the_flattened_reason_holds_the_section_on_one_line():
    output = _output("Why.\n" + SECTION)
    assert "Revision tasks: - " in str(output["reason"]) and review_loop.arbiter_tasks(str(output["reason"])) == []
    task = review_loop.revision_task(1, output)
    assert [ask.split(":")[0] for ask in task["ordered"]] == [FILE_A, FILE_B]
    assert task["surfaces"] == [FILE_A, FILE_B]


def test_with_no_arbitration_a_multi_line_reason_is_still_read():
    output = {"phase": "p1", "goal": "g", "reason": "why\n" + SECTION, "review": REVIEW, "arbitration": None}
    task = review_loop.revision_task(1, output)
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}"]
    assert task["surfaces"] == [FILE_A, FILE_B]
