"""A rectify build runs the whole suite of every package the branch touched, judged against its parent.

`select_integrate_checks` is tested on literals; `integrate_lane_checks` and the epic build's choice between it and
the phase-branch scope run against a real temporary git repository.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness.epic import Ctx
from harness.epic_build import _build_checks, _lane_checks
from harness.integrate_scope import integrate_lane_checks, select_integrate_checks

LINT = {"name": "lint", "cmd": "echo lint"}
TOOLS = {"name": "tools", "cmd": "cd src/tools && pytest -q"}
GRAPHS = {"name": "graphs", "cmd": "cd src/graphs && pytest -q"}
CARTRIDGES = {"name": "cartridges", "cmd": "cd src/cartridges && pytest -q"}
CHECKS = [LINT, TOOLS, GRAPHS, CARTRIDGES]


def _map(imports: dict[str, set[str]] | None = None) -> dict[str, object]:
    components = {k: frozenset(v) for k, v in (imports or {}).items()}
    return {"components": components, "test_reach": {}, "unresolved": frozenset(), "test_imports": {}}


def _names(scoped) -> list[str]:
    return [c["name"] for c in scoped.checks]


def test_a_changed_file_and_an_added_test_keep_both_suites_whole_and_skip_the_rest():
    scoped = select_integrate_checks(
        CHECKS, ["src/tools/app.py", "src/graphs/tests/test_new.py"], ["src/graphs/tests/test_new.py"], _map()
    )
    assert _names(scoped) == ["lint", "tools", "graphs"]
    assert [c["cmd"] for c in scoped.checks] == [LINT["cmd"], TOOLS["cmd"], GRAPHS["cmd"]]
    assert scoped.selection["components_run"] == ["src/tools", "src/graphs"]
    assert scoped.selection["components_skipped"] == ["src/cartridges"]
    assert scoped.selection["narrowed"] == {"src/tools": "whole", "src/graphs": "whole"}
    assert scoped.selection["reason"] == {"src/tools": "changed", "src/graphs": "changed"}
    assert scoped.selection["added_tests"] == ["src/graphs/tests/test_new.py"]


def test_a_component_that_imports_an_affected_one_runs_whole():
    scoped = select_integrate_checks(CHECKS, ["src/tools/app.py"], [], _map({"src/cartridges": {"src/tools"}}))
    assert _names(scoped) == ["lint", "tools", "cartridges"]
    assert scoped.selection["reason"] == {"src/tools": "changed", "src/cartridges": "imports src/tools"}
    assert scoped.selection["components_skipped"] == ["src/graphs"]


def test_a_path_outside_every_component_drops_each_pytest_check_and_keeps_the_rest():
    scoped = select_integrate_checks(CHECKS, ["docs/readme.md"], [], _map())
    assert _names(scoped) == ["lint"]
    assert scoped.selection["components_run"] == []
    assert scoped.selection["components_skipped"] == ["src/tools", "src/graphs", "src/cartridges"]


def test_an_empty_diff_runs_every_check():
    scoped = select_integrate_checks(CHECKS, [], [], _map())
    assert _names(scoped) == ["lint", "tools", "graphs", "cartridges"]
    assert set(scoped.selection["reason"].values()) == {"fallback empty diff"}


def test_a_touched_only_suite_runs_whole_with_the_longer_timeout():
    touched = {"name": "tools", "cmd": "cd src/tools && pytest -q -n auto", "touched_only": True}
    scoped = select_integrate_checks([touched], ["src/tools/app.py"], [], _map())
    assert [(c["cmd"], c["timeout"]) for c in scoped.checks] == [(touched["cmd"], 1800)]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return done.stdout


def _write(repo: Path, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)


def _repo(tmp_path: Path) -> Path:
    """`main` holds three independent packages; `feature` edits one tools file and adds one graphs test."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, "src/tools/app.py", "NAME = 'app'\n")
    _write(repo, "src/tools/tests/test_app.py", "import app\n\n\ndef test_name():\n    assert app.NAME\n")
    _write(repo, "src/graphs/gcore.py", "VALUE = 1\n")
    _write(repo, "src/graphs/tests/test_gcore.py", "import gcore\n\n\ndef test_value():\n    assert gcore.VALUE\n")
    _write(repo, "src/cartridges/cart.py", "KIND = 'c'\n")
    _write(repo, "src/cartridges/tests/test_cart.py", "import cart\n\n\ndef test_kind():\n    assert cart.KIND\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    _write(repo, "src/tools/app.py", "NAME = 'tools'\n")
    _write(repo, "src/graphs/tests/test_new.py", "import gcore\n\n\ndef test_new():\n    assert gcore.VALUE == 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "work")
    return repo


def test_the_branch_diff_against_its_parent_runs_the_touched_suites_whole(tmp_path):
    repo = _repo(tmp_path)
    scoped, selection = integrate_lane_checks(repo, "main", CHECKS)
    assert [c["name"] for c in scoped] == ["lint", "tools", "graphs"]
    assert [c["cmd"] for c in scoped] == [LINT["cmd"], TOOLS["cmd"], GRAPHS["cmd"]]
    assert selection["components_run"] == ["src/tools", "src/graphs"]
    assert selection["components_skipped"] == ["src/cartridges"]
    assert selection["added_tests"] == ["src/graphs/tests/test_new.py"]


def test_an_unreadable_diff_runs_every_check_with_a_reason(tmp_path):
    repo = _repo(tmp_path)
    scoped, selection = integrate_lane_checks(repo, "no-such-ref", CHECKS)
    assert [c["name"] for c in scoped] == ["lint", "tools", "graphs", "cartridges"]
    assert selection["components_run"] == ["src/tools", "src/graphs", "src/cartridges"]
    assert all(r.startswith("fallback diff unreadable") for r in selection["reason"].values())


def _ctx(tmp_path: Path, parent_ref: str | None) -> Ctx:
    return Ctx(
        repo=tmp_path, cartridge={"landing_areas": {"checks": CHECKS}}, runner=object(), specs={}, run_id="r1",
        date="2026-12-22", max_parallel=1, ledger_path=tmp_path / "ledger", provider_profile="p",
        runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt", assume=None, fix_attempts=None,
        initiative_id="i", default_ref="main", environ={}, parent_ref=parent_ref,
    )


def test_a_rectify_build_with_a_parent_ref_is_judged_against_the_parent(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "branch", "epic/i/integrate", "feature")
    got = _build_checks(_ctx(tmp_path, "main"), repo, "integrate")
    assert [c["name"] for c in got[0]] == ["lint", "tools", "graphs"]
    assert got == integrate_lane_checks(repo, "main", CHECKS)


def test_every_other_case_selects_as_before(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "branch", "epic/i/p1", "main")
    other = _build_checks(_ctx(tmp_path, "main"), repo, "p1")
    assert other == _lane_checks(repo, "epic/i/p1", CHECKS)
    _git(repo, "branch", "epic/i/integrate", "main")
    no_ref = _build_checks(_ctx(tmp_path, None), repo, "integrate")
    assert no_ref == _lane_checks(repo, "epic/i/integrate", CHECKS)
