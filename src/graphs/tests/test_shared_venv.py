"""The shared venv's editable-install guard: the finder mapping read with literal text, and the guard on a real
linked tree whose sync is a real command."""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from harness.epic_branches import _merge_checks
from harness.epic_build import _gate_checks, task_checks
from harness.epic_context import Ctx
from harness.epic_records import log_row
from harness.shared_venv import (
    RESTORED_CHECK,
    SYNC_ARGV,
    finder_mapping,
    guard,
    restored_row,
    run_guarded,
    stale_packages,
    sync_argv_of,
)

CHECKOUT = "/srv/lanes/coxswain"
UNDER = (
    "import sys\n"
    "MAPPING: dict[str, str] = {'agent_tools': '/srv/lanes/coxswain/src/tools/agent_tools', "
    "'harness': '/srv/lanes/coxswain/src/graphs/harness'}\n"
    "NAMESPACES: dict[str, list[str]] = {'providers': ['/srv/lanes/coxswain/src/cartridges/providers']}\n"
)
MOVED = (
    "MAPPING: dict[str, str] = {'agent_tools': "
    "'/var/tmp/pytest-of-u/pytest-0/popen-gw5/test_render_r0/clone/src/tools/agent_tools', "
    "'harness': '/srv/lanes/coxswain/src/graphs/harness'}\n"
)


def test_a_mapping_under_the_checkout_names_no_package() -> None:
    mapping = finder_mapping(UNDER)
    assert mapping == {
        "agent_tools": "/srv/lanes/coxswain/src/tools/agent_tools",
        "harness": "/srv/lanes/coxswain/src/graphs/harness",
    }
    assert stale_packages(mapping, CHECKOUT) == []


def test_a_mapping_outside_the_checkout_names_the_package() -> None:
    assert stale_packages(finder_mapping(MOVED), CHECKOUT) == ["agent_tools"]
    assert stale_packages({"core": "/srv/lanes/coxswain-old/src/cartridges/core"}, CHECKOUT) == ["core"]


def test_a_text_with_no_mapping_gives_none() -> None:
    assert finder_mapping("NAMESPACES = {}\nMAPPING = make()\n") == {}
    assert stale_packages({}, CHECKOUT) == []


def test_the_sync_is_the_cartridges_when_it_declares_one_else_the_lane_toolchains() -> None:
    assert sync_argv_of({}) == SYNC_ARGV
    assert sync_argv_of({"sync": ""}) == SYNC_ARGV
    assert sync_argv_of({"sync": "uv sync --frozen 'a b'"}) == ("uv", "sync", "--frozen", "a b")
    assert sync_argv_of({"sync": ["uv", "sync"]}) == ("uv", "sync")
    assert sync_argv_of({"sync": "uv 'unclosed"}) == SYNC_ARGV
    assert SYNC_ARGV[:3] == ("uv", "sync", "--frozen")


def test_a_package_the_re_sync_did_not_fix_is_named_as_still_mapped_outside() -> None:
    assert restored_row(["lint", "tests"], ["core"], True, "", ["core"]) == {
        "check": RESTORED_CHECK,
        "output": "the checks lint, tests left core mapped outside the checkout; "
        "re-synced, but core still mapped outside the checkout",
    }


# --- the guard, on a real linked tree --------------------------------------------------------------------------------


def _linked(tmp_path: Path, mapping_to: str) -> tuple[Path, Path, Path]:
    """A checkout with a venv holding one finder that maps `agent_tools` to `mapping_to`, and a tree linking to it."""
    checkout, tree = tmp_path / "checkout", tmp_path / "tree"
    finder = checkout / ".venv" / "lib" / "python3.12" / "site-packages" / "__editable___pkg_0_finder.py"
    finder.parent.mkdir(parents=True)
    finder.write_text(f"MAPPING: dict[str, str] = {{'agent_tools': {mapping_to!r}}}\n", encoding="utf-8")
    tree.mkdir()
    (tree / ".venv").symlink_to(checkout / ".venv")
    return checkout, tree, finder


def _rewrite_sync(target: str) -> tuple[str, ...]:
    """A real sync command that writes the finder's mapping back to `target`, run in the checkout."""
    code = (
        "import pathlib, sys; f = next(pathlib.Path('.venv').glob('lib/python*/site-packages/__editable__*_finder.py')); "
        "f.write_text('MAPPING = ' + repr({'agent_tools': sys.argv[1]}) + chr(10))"
    )
    return (sys.executable, "-c", code, target)


def test_the_guard_re_syncs_a_moved_mapping_in_the_checkout_and_says_which_check_moved_it(tmp_path: Path) -> None:
    gone = str(tmp_path / "gone" / "clone" / "src" / "tools" / "agent_tools")
    checkout, tree, finder = _linked(tmp_path, gone)
    home = str(checkout.resolve() / "src" / "tools" / "agent_tools")
    rows = guard(tree, ["tests"], _rewrite_sync(home))
    assert rows == [restored_row(["tests"], ["agent_tools"], True, "", [])]
    assert finder_mapping(finder.read_text(encoding="utf-8")) == {"agent_tools": home}


def test_run_guarded_returns_the_checks_results_and_records_the_restore(tmp_path: Path) -> None:
    checkout, tree, finder = _linked(tmp_path, str(tmp_path / "gone" / "agent_tools"))
    home = str(checkout.resolve() / "src" / "tools" / "agent_tools")
    seen: list[dict[str, object]] = []
    ran = lambda worktree, checks, **kw: [{"name": c["name"], "passed": True} for c in checks]  # noqa: E731
    results = run_guarded(ran, tree, [{"name": "tests"}], sync_argv=_rewrite_sync(home), record=seen.append)
    assert results == [{"name": "tests", "passed": True}]
    assert seen == [restored_row(["tests"], ["agent_tools"], True, "", [])]
    assert finder_mapping(finder.read_text(encoding="utf-8")) == {"agent_tools": home}


def test_the_task_gate_returns_the_restore_row_beside_its_results_and_runs_the_declared_sync(tmp_path: Path) -> None:
    checkout, tree, finder = _linked(tmp_path, str(tmp_path / "gone" / "agent_tools"))
    home = str(checkout.resolve() / "src" / "tools" / "agent_tools")
    results, rows = _gate_checks(tree, [{"name": "tests", "cmd": "true"}], env=None, sync_argv=_rewrite_sync(home))
    assert [r["name"] for r in results] == ["tests"]
    assert rows == [restored_row(["tests"], ["agent_tools"], True, "", [])]
    assert finder_mapping(finder.read_text(encoding="utf-8")) == {"agent_tools": home}


def test_a_failed_re_sync_is_a_row_saying_so(tmp_path: Path) -> None:
    _, tree, _ = _linked(tmp_path, str(tmp_path / "gone" / "agent_tools"))
    (row,) = guard(tree, ["tests"], (sys.executable, "-c", "import sys; sys.exit('no lock')"))
    assert row["check"] == RESTORED_CHECK
    assert str(row["output"]).endswith("the re-sync failed: no lock")


def test_an_intact_mapping_an_unlinked_tree_or_a_venv_with_no_finder_add_no_row(tmp_path: Path) -> None:
    checkout, tree, finder = _linked(tmp_path, "")
    finder.write_text(f"MAPPING = {{'agent_tools': {str(checkout / 'src' / 'agent_tools')!r}}}\n", encoding="utf-8")
    fails = (sys.executable, "-c", "raise SystemExit(1)")
    assert guard(tree, ["tests"], fails) == []
    finder.unlink()
    assert guard(tree, ["tests"], fails) == []
    plain = tmp_path / "plain"
    (plain / ".venv").mkdir(parents=True)
    assert guard(plain, ["tests"], fails) == []


# --- the rows reach the run: the merge, trim and settle sites log them, task_checks returns them ----------------------


def _ctx(repo: Path, areas: dict[str, object]) -> Ctx:
    return Ctx(
        repo=repo,
        cartridge={"landing_areas": areas},
        runner=None,
        specs={},
        run_id="r1",
        date="2026-12-09",
        max_parallel=1,
        ledger_path=repo / "ledger",
        provider_profile="p",
        runs_dir=repo / "runs",
        worktree_root=repo / "wt",
        assume=None,
        fix_attempts=None,
        initiative_id="i",
        default_ref="main",
        environ={"PATH": os.environ.get("PATH", "")},
    )


def test_a_row_with_no_task_record_goes_to_the_run_log(caplog: pytest.LogCaptureFixture) -> None:
    row = restored_row(["level"], ["agent_tools"], True, "", [])
    with caplog.at_level(logging.WARNING, logger="harness.epic"):
        log_row(row)
    assert caplog.messages == [f"{RESTORED_CHECK}: {row['output']}"]


def test_task_checks_returns_the_gate_and_verify_restores_beside_their_results(tmp_path: Path) -> None:
    checkout, tree, finder = _linked(tmp_path, str(tmp_path / "gone" / "agent_tools"))
    home = str(checkout.resolve() / "src" / "tools" / "agent_tools")
    away = str(tmp_path / "gone-again" / "agent_tools")
    moves = shlex.join(_rewrite_sync(away))
    ctx = _ctx(tmp_path, {"checks": [{"name": "tests", "cmd": "true"}], "sync": list(_rewrite_sync(home))})
    results, verified, rows = task_checks(
        ctx, tree, phase="guard", label="@settle-t1", verify=[f"cd {shlex.quote(str(checkout))} && {moves}"]
    )
    assert [r["name"] for r in results] == ["tests"]
    assert [r["name"] for r in verified] == ["verify-1"]
    assert rows == [
        restored_row(["tests"], ["agent_tools"], True, "", []),
        restored_row(["verify-1"], ["agent_tools"], True, "", []),
    ]
    assert finder_mapping(finder.read_text(encoding="utf-8")) == {"agent_tools": home}


def test_the_merge_level_checks_log_their_restore_to_the_run_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    checkout, tree, finder = _linked(tmp_path, str(tmp_path / "gone" / "agent_tools"))
    home = str(checkout.resolve() / "src" / "tools" / "agent_tools")
    run = _merge_checks(
        _ctx(repo, {"level_checks": [{"name": "level", "cmd": "true"}], "sync": list(_rewrite_sync(home))}), "guard"
    )
    assert run is not None
    with caplog.at_level(logging.WARNING, logger="harness.epic"):
        assert run(tree) == (True, "")
    assert caplog.messages == [f"{RESTORED_CHECK}: {restored_row(['level'], ['agent_tools'], True, '', [])['output']}"]
    assert finder_mapping(finder.read_text(encoding="utf-8")) == {"agent_tools": home}
