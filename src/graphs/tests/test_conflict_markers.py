"""`conflict_markers`: where a rectify build left markers, and the refusal that names the first. The pure functions take
literal text; the edge runs against a real temporary git repository. The refusal in the build gate is proven end to end
in `smoke/test_rectify_markers.py`."""

import subprocess
from pathlib import Path

import pytest

from harness import conflict_markers

CONFLICT = "one\n<<<<<<< ours\nA\n|||||||\nbase\n=======\nB\n>>>>>>> theirs\ntail\n"


FILES = {
    "z.txt": ">>>>>>> x\n",
    "a.txt": CONFLICT,
    "b.txt": "<<<<<<<\r\nx = '<<<<<<< not at a start'\n>>>>>>>",  # bare and CRLF count; mid-line does not
    "c.txt": "fine\n",
    "d.py": "x = 1\n=======\ny = 2\n",  # the separator a build left after deleting the other markers
    "e.md": "Title\n=======\n",  # a heading underline
}
FOUND = [("a.txt", 2), ("a.txt", 4), ("a.txt", 6), ("a.txt", 8), ("b.txt", 1), ("b.txt", 3), ("z.txt", 1)]


def test_each_marker_form_is_found_with_its_one_based_line_in_sorted_paths():
    assert conflict_markers.marker_lines(FILES, {"a.txt"}) == FOUND


def test_a_lone_separator_counts_only_in_a_path_of_the_conflicted_set():
    assert conflict_markers.marker_lines(FILES, {"a.txt", "d.py"}) == sorted([*FOUND, ("d.py", 2)])
    assert conflict_markers.marker_lines(FILES, {"a.txt", "e.md"}) == sorted([*FOUND, ("e.md", 2)])
    # d.py and e.md are not part of the conflict, and a.txt's own `=======` goes with it
    assert conflict_markers.marker_lines(FILES, frozenset()) == [m for m in FOUND if m != ("a.txt", 6)]


@pytest.mark.parametrize(("found", "want"), [
    ([], None),
    ([("shared.txt", 3)], "markers remain in shared.txt:3"),
    ([("shared.txt", 3), ("a.py", 9), ("a.py", 12)], "markers remain in shared.txt:3 (and 2 more)"),
])
def test_the_refusal_names_the_first_location_and_counts_the_rest(found, want):
    assert conflict_markers.refusal(found) == want


@pytest.mark.parametrize(("task", "want"), [
    ("p1-rectify", True),
    ("p1-rectify-2", True),
    ("p1-rectify-3", True),
    ("p1-rectify-12", True),
    ("p1-rectify-1", False),
    ("p1-rectify-abc", False),
    ("p1-rectifying", False),
    ("rectify", False),
    ("p1-t1", False),
])
def test_only_the_ids_landing_ops_files_for_a_rectify_task_are_rectify_tasks(task, want):
    assert conflict_markers.is_rectify_task(task) is want


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


def test_the_listing_is_empty_without_ranges():
    assert conflict_markers.rectify_listing([]) == ""


def test_a_file_the_build_did_not_resolve_still_holds_the_gate_and_is_listed_in_the_prompt(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "one.txt").write_text(CONFLICT)
    (repo / "two.txt").write_text(CONFLICT)
    (repo / "notes.py").write_text('DOC = """\nTitle\n=======\n"""\n')  # tracked, unrelated, a legitimate underline
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "merge with its markers")
    (repo / "one.txt").write_text("resolved\n")  # the build resolved one file only
    _git(repo, "commit", "-q", "-am", "resolve one")
    conflicted = conflict_markers.conflicted_paths(repo, "HEAD~1")  # the base the build started from
    assert conflicted == {"one.txt", "two.txt"}
    left = conflict_markers.marker_lines(conflict_markers.marked_files(repo, conflicted), conflicted)
    assert conflict_markers.refusal(left) == "markers remain in two.txt:2 (and 3 more)"
    note = conflict_markers.rectify_note("p1-rectify", repo)
    assert "## Conflict markers to remove" in note and "- two.txt: 2-8" in note
    assert "one.txt" not in note and "notes.py" not in note
    assert conflict_markers.rectify_note("p1-t1", repo) == ""
