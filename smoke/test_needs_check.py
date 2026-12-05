"""The pre-build needs check runs against a real git worktree: a missing dependency is reported, a present one is not."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from harness.epic_phase import missing_by_task

LIB = 'ITEM_STATES = ("queued", "removed")\n\n\ndef load_rows():\n    return []\n'


def repo_with(root: Path, files: dict[str, str]) -> Path:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init", "-q")
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git("add", "-A")
    git("-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "base")
    return root


def check(root: Path, body: str, phase: str = "p2-later") -> dict[str, list[str]]:
    tasks = [{"id": "t1-probe", "title": "probe", "body": body}]
    return missing_by_task(SimpleNamespace(repo=root), root, tasks, phase)


def test_a_dependency_defined_on_the_base_is_not_reported(tmp_path: Path) -> None:
    root = repo_with(tmp_path, {"src/lib.py": LIB})
    assert check(root, "An earlier phase added `load_rows` to `src/lib.py`.") == {}


def test_a_function_absent_from_the_base_is_reported_by_name(tmp_path: Path) -> None:
    root = repo_with(tmp_path, {"src/lib.py": LIB})
    found = check(root, "An earlier phase added `finish_removed` to `src/lib.py`.")
    assert list(found) == ["t1-probe"]
    assert "`finish_removed`" in found["t1-probe"][0]


def test_a_state_present_only_as_a_string_is_not_reported(tmp_path: Path) -> None:
    root = repo_with(tmp_path, {"src/lib.py": LIB})
    assert check(root, "An earlier phase added a `removed` state to `src/lib.py`.") == {}


def test_a_new_identifier_beside_an_earlier_phase_one_is_not_reported(tmp_path: Path) -> None:
    root = repo_with(tmp_path, {"src/lib.py": LIB})
    assert check(root, "p1 added `load_rows`; add `finish_dead` beside it.") == {}


def test_a_file_missing_from_the_base_is_reported(tmp_path: Path) -> None:
    root = repo_with(tmp_path, {"src/lib.py": LIB})
    found = check(root, "An earlier phase added `src/store.py`.")
    assert "`src/store.py`" in found["t1-probe"][0]


def test_a_worktree_that_is_not_a_repository_skips_the_check(tmp_path: Path) -> None:
    assert check(tmp_path, "An earlier phase added `finish_removed`.") == {}


def test_a_repository_with_no_commit_skips_the_check(tmp_path: Path) -> None:
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True, capture_output=True)
    assert check(tmp_path, "An earlier phase added `finish_removed`.") == {}
