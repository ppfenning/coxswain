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


def test_a_surface_is_the_token_before_the_first_colon_with_markdown_stripped():
    reason = ("why\nRevision tasks:\n- a/b: dir edit\n- setup.cfg: suffix edit\n- fix the thing: not a path\n"
              "- Lane: x\n- `src/a.py`: one\n- **docs/y.md**: two\n- src/a.py: three\n")
    task = review_loop.revision_task(1, _output(reason))
    assert task["ordered"] == ["a/b: dir edit", "setup.cfg: suffix edit", "fix the thing: not a path", "Lane: x",
                               "src/a.py: one", "docs/y.md: two", "src/a.py: three"]
    assert task["surfaces"] == ["a/b", "setup.cfg", "src/a.py", "docs/y.md"]


def test_a_loose_list_with_blank_lines_between_its_items_keeps_every_task_and_surface():
    reason = f"Why.\n\nRevision tasks:\n\n- {FILE_A}: {EDIT_A}\n\n- {FILE_B}: {EDIT_B}\n\n- Lane: rerun it\n"
    task = review_loop.revision_task(1, _output(reason))
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}", "Lane: rerun it"]
    assert task["surfaces"] == [FILE_A, FILE_B]


def test_a_closing_sentence_under_the_last_item_is_not_part_of_its_edit():
    reason = f"Revision tasks:\n- {FILE_A}: {EDIT_A}\n- {FILE_B}: {EDIT_B}\nThat is all the arbiter asks.\n"
    task = review_loop.revision_task(1, _output(reason))
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}"]
    assert "That is all" not in str(task["body"])


def test_a_task_that_names_no_file_for_its_edit_stays_an_ask_and_adds_no_surface():
    task = review_loop.revision_task(1, _output(f"Revision tasks:\n- {FILE_A}: {EDIT_A}\n- Lane: regenerate the snapshot\n"))
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", "Lane: regenerate the snapshot"]
    assert task["surfaces"] == [FILE_A]


def test_a_blank_line_between_the_header_and_the_first_item_does_not_lose_the_tasks():
    task = review_loop.revision_task(1, _output("Why.\n\nRevision tasks:\n\n" + SECTION.split("\n", 1)[1]))
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}"]
    assert task["surfaces"] == [FILE_A, FILE_B]
    assert "No other change is requested" not in str(task["body"])


def test_the_header_and_the_list_marker_may_be_written_in_the_other_markdown_forms():
    wanted = [f"{FILE_A}: {EDIT_A}", f"{FILE_B}: {EDIT_B}"]
    headers = ("**Revision tasks:**", "Revision tasks (by file):", "## Revision tasks:", "revision tasks:")
    for header, marks in zip(headers, (("*", "*"), ("1.", "2."), ("1)", "2)"), ("+", "+")), strict=True):
        reason = f"Why.\n{header}\n{marks[0]} {FILE_A}: {EDIT_A}\n{marks[1]} {FILE_B}: {EDIT_B}\n"
        task = review_loop.revision_task(1, _output(reason))
        assert (task["ordered"], task["surfaces"]) == (wanted, [FILE_A, FILE_B]), (header, marks)
        assert "No other change is requested" not in str(task["body"])


def test_an_edit_that_wraps_onto_a_continuation_line_is_kept_whole():
    reason = f"Revision tasks:\n- {FILE_A}: {EDIT_A},\n  then rerun it\n- {FILE_B}: {EDIT_B}\n"
    task = review_loop.revision_task(1, _output(reason))
    assert task["ordered"] == [f"{FILE_A}: {EDIT_A}, then rerun it", f"{FILE_B}: {EDIT_B}"]
    assert task["surfaces"] == [FILE_A, FILE_B]


def test_a_reason_naming_the_section_inline_with_no_list_builds_from_the_reviewers():
    task = review_loop.revision_task(1, _output("Revision tasks: see above"))
    assert task["ordered"] == ["lib/x.py: No other change is requested"] and task["surfaces"] == []


def test_the_raw_reasoning_is_read_though_the_flattened_reason_holds_the_section_on_one_line():
    output = _output("Why.\n" + SECTION)
    assert "\n" not in str(output["reason"])
    task = review_loop.revision_task(1, output)
    assert [ask.split(":")[0] for ask in task["ordered"]] == [FILE_A, FILE_B]
    assert task["surfaces"] == [FILE_A, FILE_B]
