import subprocess
import sys
from pathlib import Path

from devtools.merge_timings import merge_timings, render

SCRIPT = Path(__file__).resolve().parents[1] / "devtools" / "merge_timings.py"


def run_driver(base: str, ours: str, theirs: str, tmp_path: Path):
    paths = []
    for name, text in (("base", base), ("ours", ours), ("theirs", theirs)):
        path = tmp_path / f"{name}.json"
        path.write_text(text)
        paths.append(path)
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, paths)], capture_output=True, text=True
    )
    return done.returncode, paths[1]


def test_two_sides_adding_different_keys_union_sorted():
    merged = merge_timings({"b": 1.0}, {"b": 1.0, "c": 3.0}, {"a": 2.0, "b": 1.0})
    assert list(merged.items()) == [("a", 2.0), ("b", 1.0), ("c", 3.0)]


def test_same_key_changed_differently_takes_theirs():
    assert merge_timings({"a": 1.0}, {"a": 2.0}, {"a": 3.0}) == {"a": 3.0}


def test_key_deleted_on_one_side_with_other_unchanged_is_removed():
    assert merge_timings({"a": 1.0, "b": 2.0}, {"b": 2.0}, {"a": 1.0, "b": 2.0}) == {"b": 2.0}
    assert merge_timings({"a": 1.0, "b": 2.0}, {"a": 1.0, "b": 2.0}, {"b": 2.0}) == {"b": 2.0}


def test_delete_against_change_keeps_the_change():
    assert merge_timings({"a": 1.0}, {}, {"a": 5.0}) == {"a": 5.0}
    assert merge_timings({"a": 1.0}, {"a": 5.0}, {}) == {"a": 5.0}


def test_key_absent_on_both_sides_is_gone():
    assert merge_timings({"a": 1.0}, {}, {}) == {}


def test_render_uses_ours_indent_and_trailing_newline():
    assert render({"a": 1}, '{\n    "x": 1\n}\n') == '{\n    "a": 1\n}\n'
    assert render({"a": 1}, '{"x": 1}') == '{\n  "a": 1\n}'


def test_driver_writes_the_merge_over_ours(tmp_path):
    code, ours = run_driver('{\n  "b": 1\n}\n', '{\n  "b": 1,\n  "c": 3\n}\n', '{\n  "a": 2,\n  "b": 1\n}\n', tmp_path)
    assert code == 0
    assert ours.read_text() == '{\n  "a": 2,\n  "b": 1,\n  "c": 3\n}\n'


def test_invalid_json_exits_one_and_leaves_ours_untouched(tmp_path):
    ours_text = '{\n  "a": 1\n}\n'
    for bad in ("{not json", '["a"]', '{"a": "slow"}', '{"a": true}'):
        for position in range(3):
            texts = [ours_text, ours_text, ours_text]
            texts[position] = bad
            code, ours = run_driver(*texts, tmp_path)
            assert code == 1
            if position != 1:
                assert ours.read_text() == ours_text
            else:
                assert ours.read_text() == bad


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


def test_git_merge_of_two_branches_adding_keys_completes_without_conflict(tmp_path):
    repo = tmp_path / "repo"
    (repo / "smoke").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "merge.timings.driver", f'"{sys.executable}" "{SCRIPT}" %O %A %B')
    (repo / ".gitattributes").write_text("smoke/timings.json merge=timings\n")
    timings = repo / "smoke" / "timings.json"
    timings.write_text('{\n  "smoke/test_m.py": 1.0\n}\n')
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    for branch, key in (("one", "smoke/test_z.py"), ("two", "smoke/test_a.py")):
        git(repo, "checkout", "-q", "-b", branch, "main")
        timings.write_text(f'{{\n  "{key}": 2.0,\n  "smoke/test_m.py": 1.0\n}}\n')
        git(repo, "commit", "-q", "-am", branch)
    git(repo, "checkout", "-q", "one")
    git(repo, "merge", "-q", "--no-edit", "two")
    assert timings.read_text() == (
        '{\n  "smoke/test_a.py": 2.0,\n  "smoke/test_m.py": 1.0,\n  "smoke/test_z.py": 2.0\n}\n'
    )
