"""A new smoke file is named in smoke/timings.json at a placeholder; the pure core takes literals, the edge a git worktree."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from harness.epic_build import _fold_smoke_timings
from harness.epic_types import BuildRecord
from harness.smoke_timings import (
    DEFAULT_SECONDS,
    folded_timings,
    placeholder_seconds,
    smoke_files,
    timings_text,
    with_new_smoke_files,
)

OLD = {"smoke/test_a.py": 1.5, "smoke/test_b.py": 4.0, "smoke/test_c.py": 10.0}


def test_a_missing_smoke_file_is_added_at_the_placeholder_and_the_rest_is_unchanged():
    given = dict(OLD)
    grown = with_new_smoke_files(given, ["smoke/test_a.py", "smoke/test_d.py"], 4.0)
    assert grown == {**OLD, "smoke/test_d.py": 4.0}
    assert given == OLD


def test_a_mapping_that_names_every_file_comes_back_equal():
    assert with_new_smoke_files(OLD, list(OLD), 4.0) == OLD


def test_an_empty_mapping_falls_back_to_the_constant_and_a_full_one_to_its_median():
    assert placeholder_seconds({}) == DEFAULT_SECONDS
    assert placeholder_seconds(OLD) == 4.0
    assert placeholder_seconds({"a": 1.0, "b": 2.0}) == 1.5


def test_the_written_text_matches_the_committed_layout():
    text = timings_text({"smoke/test_b.py": 4, "smoke/test_a.py": 1.5})
    assert text == '{\n"smoke/test_a.py": 1.5,\n"smoke/test_b.py": 4\n}\n'


def test_smoke_files_keeps_test_modules_only_under_the_smoke_key():
    assert smoke_files(["conftest.py", "test_b.py", "plan.py", "test_a.py", "test_x.txt"]) == [
        "smoke/test_a.py",
        "smoke/test_b.py",
    ]


def test_folding_adds_one_line_per_new_file_and_reports_nothing_to_do_otherwise():
    text = timings_text(OLD)
    new, note = folded_timings(text, ["smoke/test_a.py", "smoke/test_z.py"])
    assert note is None
    assert new == text.replace('"smoke/test_c.py": 10.0\n', '"smoke/test_c.py": 10.0,\n"smoke/test_z.py": 4.0\n')
    assert folded_timings(text, list(OLD)) == (None, None)


def test_a_malformed_timings_file_is_a_note_not_an_error():
    for text in ("{", "[1]", '{"smoke/test_a.py": "slow"}'):
        new, note = folded_timings(text, ["smoke/test_a.py"])
        assert new is None
        assert note is not None and note.startswith("smoke/timings.json is malformed; left alone")


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def tree_with(tmp_path: Path, timings: str) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / "smoke").mkdir()
    (tmp_path / "smoke" / "test_old.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (tmp_path / "smoke" / "timings.json").write_text(timings, encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def record() -> BuildRecord:
    return {"id": "t", "phase": "p", "branch": "b", "evidence": []}


def test_the_edge_amends_the_added_entry_into_the_one_commit(tmp_path):
    tree = tree_with(tmp_path, '{\n"smoke/test_old.py": 2.5\n}\n')
    (tree / "smoke" / "test_new.py").write_text("def test_y(): pass\n", encoding="utf-8")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "task")
    before = git(tree, "rev-list", "--count", "HEAD")
    rec = record()
    assert _fold_smoke_timings(tree, rec) is True
    assert git(tree, "rev-list", "--count", "HEAD") == before
    committed = json.loads(git(tree, "show", "HEAD:smoke/timings.json"))
    assert committed == {"smoke/test_old.py": 2.5, "smoke/test_new.py": 2.5}
    assert git(tree, "status", "--porcelain") == ""
    assert "smoke_timings_note" not in rec


def test_the_edge_is_a_no_op_without_a_timings_file_or_a_new_file(tmp_path):
    bare = tmp_path / "bare"
    bare.mkdir()
    git(bare, "init", "-q")
    assert _fold_smoke_timings(bare, record()) is False
    (tmp_path / "named").mkdir()
    named = tree_with(tmp_path / "named", '{\n"smoke/test_old.py": 2.5\n}\n')
    head = git(named, "rev-parse", "HEAD")
    assert _fold_smoke_timings(named, record()) is False
    assert git(named, "rev-parse", "HEAD") == head


def test_the_edge_leaves_a_malformed_timings_file_alone_and_notes_it(tmp_path):
    tree = tree_with(tmp_path, "{not json")
    (tree / "smoke" / "test_new.py").write_text("def test_y(): pass\n", encoding="utf-8")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "task")
    head = git(tree, "rev-parse", "HEAD")
    rec = record()
    assert _fold_smoke_timings(tree, rec) is False
    assert (tree / "smoke" / "timings.json").read_text(encoding="utf-8") == "{not json"
    assert git(tree, "rev-parse", "HEAD") == head
    assert rec["smoke_timings_note"].startswith("smoke/timings.json is malformed")
