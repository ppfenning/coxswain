"""What each in-flight branch adds: pure parsing on literals, and the edge against a real temporary git repository."""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness.branch_names import added_names_by_initiative, names_in_source, parse_name_status

KEPT = "src/tools/agent_tools/chair_kept_causes.py"
IDENTITY = ("-c", "user.name=tester", "-c", "user.email=tester@example.invalid")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *IDENTITY, "-C", str(repo), *args], check=True, capture_output=True, timeout=60)


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def repo_with_branch(tmp_path: Path) -> Path:
    """A repository whose main holds `base.py`; branch `init/demo` adds `KEPT` and edits `base.py`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "base.py", "OLD = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "init/demo")
    write(repo, KEPT, "KEPT_CAUSES = frozenset({'a'})\n\n\ndef kept() -> int:\n    return 1\n\n\nclass Cause:\n    pass\n")
    write(repo, "base.py", "OLD = 1\nNEW: int = 2\n")
    write(repo, "notes.txt", "KEPT_NOT_A_NAME = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work")
    git(repo, "checkout", "-q", "main")
    return repo


def test_names_in_source_lists_top_level_functions_classes_and_constants_only() -> None:
    source = "KEPT_CAUSES = 1\nA, B = 1, 2\nX: int = 3\n\n\ndef f():\n    inner = 1\n\n\nclass C:\n    attr = 1\n\n\nasync def g(): ...\n"
    assert names_in_source(source) == {"KEPT_CAUSES", "X", "f", "C", "g"}


def test_names_in_source_of_a_file_that_does_not_parse_is_empty() -> None:
    assert names_in_source("def broken(:\n") == frozenset()


def test_parse_name_status_pairs_each_status_with_its_path() -> None:
    assert parse_name_status("A\tsrc/a.py\nM\tsrc/b.py\n\n") == [("A", "src/a.py"), ("M", "src/b.py")]


def test_a_branch_reports_the_path_it_adds_and_the_names_in_its_added_and_changed_python(tmp_path: Path) -> None:
    repo = repo_with_branch(tmp_path)
    found = added_names_by_initiative(repo, {"demo": "init/demo"}, "main")
    assert found["demo"] == {KEPT, "notes.txt", "KEPT_CAUSES", "kept", "Cause", "OLD", "NEW"}


def test_a_branch_that_cannot_be_read_is_none_beside_one_that_can(tmp_path: Path) -> None:
    repo = repo_with_branch(tmp_path)
    found = added_names_by_initiative(repo, {"demo": "init/demo", "ghost": "init/ghost"}, "main")
    assert found["ghost"] is None
    assert KEPT in (found["demo"] or ())


def test_a_branch_that_adds_nothing_is_the_empty_set_not_none(tmp_path: Path) -> None:
    repo = repo_with_branch(tmp_path)
    git(repo, "branch", "init/same", "main")
    assert added_names_by_initiative(repo, {"same": "init/same"}, "main") == {"same": frozenset()}


def test_a_base_that_is_missing_makes_every_branch_none(tmp_path: Path) -> None:
    repo = repo_with_branch(tmp_path)
    assert added_names_by_initiative(repo, {"demo": "init/demo"}, "origin/absent") == {"demo": None}


def test_a_directory_that_is_not_a_repository_is_none(tmp_path: Path) -> None:
    assert added_names_by_initiative(tmp_path / "missing", {"demo": "init/demo"}, "main") == {"demo": None}


def test_a_stale_base_lists_what_main_already_has_and_the_current_base_does_not(tmp_path: Path) -> None:
    repo = repo_with_branch(tmp_path)
    git(repo, "branch", "stale", "main")
    write(repo, "later.py", "LATER = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "later")
    git(repo, "branch", "init/late", "main")
    current = added_names_by_initiative(repo, {"late": "init/late"}, "main")
    stale = added_names_by_initiative(repo, {"late": "init/late"}, "stale")
    assert current == {"late": frozenset()}
    assert stale == {"late": {"later.py", "LATER"}}
