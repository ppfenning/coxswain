"""`conflict_markers`: where a rectify build left markers, and the refusal that names the first. The pure functions take
literal text; the edge runs against a real temporary git repository. The refusal in the build gate is proven end to end
in `smoke/test_rectify_markers.py`."""

import subprocess
from pathlib import Path

import pytest

from harness import conflict_markers

CONFLICT = "one\n<<<<<<< ours\nA\n|||||||\nbase\n=======\nB\n>>>>>>> theirs\ntail\n"


def test_each_marker_form_is_found_with_its_one_based_line_and_the_equals_line_is_not():
    assert conflict_markers.marker_lines({"a.txt": CONFLICT}) == [("a.txt", 2), ("a.txt", 4), ("a.txt", 8)]


def test_bare_markers_and_crlf_lines_count_and_a_marker_inside_a_line_does_not():
    text = "<<<<<<<\r\nx = '<<<<<<< not at a start'\n>>>>>>>"
    assert conflict_markers.marker_lines({"b.txt": text}) == [("b.txt", 1), ("b.txt", 3)]


def test_paths_come_out_sorted_and_clean_files_name_nothing():
    files = {"z.txt": ">>>>>>> x\n", "a.txt": "<<<<<<< y\n", "m.txt": "fine\n"}
    assert conflict_markers.marker_lines(files) == [("a.txt", 1), ("z.txt", 1)]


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


def test_the_edge_reads_what_head_changes_against_its_first_parent_and_what_the_patch_touched(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "keep.txt").write_text("keep\n")
    (repo / "gone.txt").write_text("gone\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    (repo / "shared.txt").write_text(CONFLICT)
    (repo / "gone.txt").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    patch = "diff --git a/keep.txt b/keep.txt\n--- a/keep.txt\n+++ b/keep.txt\n@@ -1 +1 @@\n-x\n+keep\n"
    assert conflict_markers.changed_files(repo, patch) == {"keep.txt": "keep\n", "shared.txt": CONFLICT}


def test_ranges_group_marker_lines_into_one_first_last_per_file_sorted():
    found = [("a.py", 5), ("a.py", 9), ("b.py", 2), ("a.py", 7)]
    assert conflict_markers.marker_ranges(found) == ["a.py: 5-9", "b.py: 2-2"]
    assert conflict_markers.marker_ranges([]) == []


def test_the_listing_names_each_range_for_a_rectify_task_and_is_empty_for_any_other():
    listing = conflict_markers.rectify_listing("p1-rectify", ["a.py: 5-9", "b.py: 2-2"])
    assert "- a.py: 5-9\n- b.py: 2-2" in listing
    assert conflict_markers.rectify_listing("p1-t1", ["a.py: 5-9"]) == ""
    assert conflict_markers.rectify_listing("p1-rectify", []) == ""


def test_a_file_the_patch_does_not_touch_still_holds_the_gate_and_is_listed_in_the_prompt(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "one.txt").write_text(CONFLICT)
    (repo / "two.txt").write_text(CONFLICT)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "merge with its markers")
    (repo / "one.txt").write_text("resolved\n")  # the build resolved one file only
    _git(repo, "commit", "-q", "-am", "resolve one")
    patch = "diff --git a/one.txt b/one.txt\n--- a/one.txt\n+++ b/one.txt\n@@ -1 +1 @@\n-x\n+resolved\n"
    left = conflict_markers.marker_lines(conflict_markers.changed_files(repo, patch))
    assert conflict_markers.refusal(left) == "markers remain in two.txt:2 (and 2 more)"
    note = conflict_markers.rectify_note("p1-rectify", repo)
    assert "- two.txt: 2-8" in note and "one.txt" not in note
    assert conflict_markers.rectify_note("p1-t1", repo) == ""
