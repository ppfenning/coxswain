"""The initiative review's revision built from the arbiter's own `Revision tasks:` section.

The inputs are what the `phase-review` graph produces: the arbitration keeps its raw multi-line `reasoning`, and the
round's `reason` is that reasoning flattened to one line."""

from __future__ import annotations

from graphs.delivery import phase_review
from harness import initiative_review, review_loop

EDIT_A = "at line 207, set pr_ref to None when the stacks predicate is true"
EDIT_B = "make the held case reach hold_reason"
FILE_A = "src/graphs/harness/epic_phase.py"
FILE_B = "smoke/test_stacked_phase_prs.py"
SECTION = f"Revision tasks:\n- {FILE_A}: {EDIT_A}\n- {FILE_B}: {EDIT_B}\n"
REVIEW = {"verdict": "revise", "findings": [
    {"charter_principle": "", "detail": "No other change is requested", "file": "lib/x.py"}]}


def _output(reasoning: str) -> dict[str, object]:
    """The graph's own result for an arbiter that decided with `reasoning`."""
    arbitration = {"verdict": "revise", "sided_with": "charter", "reasoning": reasoning}
    reason = phase_review._reason("revise", REVIEW, None, arbitration)
    return {**phase_review._result({"run_id": "r", "date": "d", "phase": "p1", "goal": "Ship it."}, "revise", reason,
                                   review=REVIEW, arbitration=arbitration)}


def test_the_arbiters_tasks_alone_make_the_initiative_revision_and_their_files_its_surfaces():
    output = _output("Held case is wrong.\n\n" + SECTION + "- Lane: rerun the phase smoke\n")
    assert "\n" not in str(output["reason"])
    task = initiative_review.revision_task("ship", 1, output)
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}", "Lane: rerun the phase smoke"]
    assert task["surfaces"] == [FILE_A, FILE_B]
    assert "No other change is requested" not in str(task["body"])
    assert f"- {FILE_B}: {EDIT_B}" in str(task["body"])


def test_a_reason_with_no_tasks_section_builds_the_revision_from_the_reviewers():
    task = initiative_review.revision_task("ship", 1, _output("Held case is wrong."))
    assert task["ordered"] == ["lib/x.py: No other change is requested"] and task["surfaces"] == []


def test_a_phase_revision_carries_the_arbiters_tasks_too():
    task = review_loop.revision_task(1, _output(SECTION))
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}"]
    assert task["surfaces"] == [FILE_A, FILE_B]


def test_the_raw_reasoning_is_read_though_the_flattened_reason_holds_the_section_on_one_line():
    output = _output("Why.\n" + SECTION)
    assert "Revision tasks: - " in str(output["reason"])
    task = initiative_review.revision_task("ship", 1, output)
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}"]


def _edits(reasoning: str) -> list[str]:
    return [edit for _, edit in review_loop.arbiter_tasks(reasoning)]


def test_a_hard_wrapped_edit_is_one_item():
    assert review_loop.arbiter_tasks(f"Revision tasks:\n- {FILE_A}: set it\n  to None\n- {FILE_B}: {EDIT_B}\n") == [
        (FILE_A, "set it to None"), (FILE_B, EDIT_B)]


def test_a_loose_list_with_blank_lines_keeps_every_item():
    assert _edits("Revision tasks:\n\n- one\n\n- two\n\nThe rest is prose.\n") == ["one", "two"]


def test_no_header_gives_no_tasks():
    assert review_loop.arbiter_tasks("Held case is wrong.") == []


def test_an_item_that_names_its_file_in_prose_still_fences_that_file():
    tasks = review_loop.arbiter_tasks("Revision tasks:\n- src/a.py: edit\n- In src/b.py, edit\n- Lane: rerun the suite\n")
    assert review_loop._surfaces_of(tasks) == ["src/a.py", "src/b.py"]


def test_a_root_file_and_a_path_with_a_line_number_are_fenced():
    tasks = review_loop.arbiter_tasks("Revision tasks:\n- README.md: edit\n- In src/a.py:207, edit\n- Lane: rerun the suite\n")
    assert review_loop._surfaces_of(tasks) == ["README.md", "src/a.py"]
