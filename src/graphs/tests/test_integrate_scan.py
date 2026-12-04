"""The integrate phase's marker scan reads only the paths its conflict task carries, and a store it cannot read fails it.

Pure inputs: a tree of literals and a sqlite store; no stand-in for any of the code's own seams.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness import epic, epic_branches, store_queue
from harness.store_migrate import open_store
from harness.store_write import Store

INITIATIVE = "demo-initiative"
BLOCK = "<<<<<<< ours\na\n=======\nb\n>>>>>>> theirs\n"


def _store() -> Store:
    return Store(open_store("sqlite:///:memory:", "2026-12-04T00:00:00+00:00"))


def _git(repo: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=repo, check=check,
                          capture_output=True, text=True)
    return done.stdout


def _ctx(tmp_path: Path, store: Store | None, repo: Path | None = None) -> epic.Ctx:
    return epic.Ctx(
        repo=repo or tmp_path, cartridge={}, runner=None, specs={}, run_id="r1", date="2026-12-04", max_parallel=1,
        ledger_path=tmp_path / "ledger", provider_profile="p", runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt",
        assume=None, fix_attempts=None, initiative_id=INITIATIVE, default_ref="main", store=store,
    )


def _tree_quoting_a_block(tmp_path: Path) -> Path:
    """Two tracked files that each hold a complete marker block: one the conflict names, one that merely quotes it."""
    tree = tmp_path / "tree"
    tree.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tree, check=True)
    (tree / "quoted.md").write_text(BLOCK, encoding="utf-8")
    (tree / "shared.md").write_text(BLOCK, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
    return tree


def _file_integrate_row(store: Store, conflict_paths: list[str]) -> None:
    store_queue.upsert(store.conn, {
        "kind": "task", "initiative": INITIATIVE, "task_id": "integrate-rectify", "phase": "integrate", "state": "ready",
        "needs": [], "surfaces": [], "title": "t", "body": "b",
        "extra": {"id": "integrate-rectify", "phase": "integrate", "conflict_paths": conflict_paths},
        "updated_at": "2026-12-04T00:00:00Z", "updated_by": "t",
    })


def test_a_gate_failure_integrate_task_is_not_held_by_a_file_quoting_a_marker_block(tmp_path: Path) -> None:
    store, tree = _store(), _tree_quoting_a_block(tmp_path)
    _file_integrate_row(store, [])
    check = epic_branches._merge_checks(_ctx(tmp_path, store), "integrate")
    assert check is not None and check(tree) == (True, "")


def test_a_conflict_integrate_task_holds_on_its_own_path_and_names_the_lines(tmp_path: Path) -> None:
    store, tree = _store(), _tree_quoting_a_block(tmp_path)
    _file_integrate_row(store, ["shared.md"])
    check = epic_branches._merge_checks(_ctx(tmp_path, store), "integrate")
    assert check is not None
    passed, reason = check(tree)
    assert not passed and "shared.md lines 1-5" in reason and "quoted.md" not in reason, reason


def test_an_integrate_row_with_no_conflict_paths_passes_a_tree_that_holds_a_marker_block_unscanned(tmp_path: Path) -> None:
    """The documented limit: a row filed before `conflict_paths` existed, or with empty `paths`, is not scanned."""
    store, tree = _store(), _tree_quoting_a_block(tmp_path)
    store_queue.upsert(store.conn, {
        "kind": "task", "initiative": INITIATIVE, "task_id": "integrate-rectify", "phase": "integrate", "state": "ready",
        "needs": [], "surfaces": [], "title": "t", "body": "b", "extra": {"id": "integrate-rectify", "phase": "integrate"},
        "updated_at": "2026-12-04T00:00:00Z", "updated_by": "t",
    })
    check = epic_branches._merge_checks(_ctx(tmp_path, store), "integrate")
    assert check is not None and check(tree) == (True, "")


FAILING_LEVEL = [{"name": "level", "cmd": "exit 1"}]


def _level_ctx(tmp_path: Path, store: Store, *, initiative_ahead: bool) -> epic.Ctx:
    """A repo whose `init/x` is the initiative tip and whose integrate branch holds it, or lags one commit behind it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "f.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "branch", f"epic/{INITIATIVE}/integrate")
    _git(repo, "branch", "init/x")
    if initiative_ahead:
        _git(repo, "checkout", "-q", "init/x")
        (repo / "f.txt").write_text("two\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "initiative moved")
    return epic.Ctx(
        repo=repo, cartridge={"landing_areas": {"level_checks": FAILING_LEVEL}}, runner=None, specs={}, run_id="r1",
        date="2026-12-04", max_parallel=1, ledger_path=tmp_path / "ledger", provider_profile="p", runs_dir=tmp_path / "runs",
        worktree_root=tmp_path / "wt", assume=None, fix_attempts=None, initiative_id=INITIATIVE, default_ref="main",
        store=store, initiative_branch="init/x",
    )


def test_a_gate_failure_integrate_task_on_the_initiative_tip_still_runs_the_level_checks(tmp_path: Path) -> None:
    """The merged tree holds the parent's content, which the initiative's checks never saw."""
    store = _store()
    _file_integrate_row(store, [])
    ctx = _level_ctx(tmp_path, store, initiative_ahead=False)
    assert ctx.level_checks == FAILING_LEVEL
    check = epic_branches._merge_checks(ctx, "integrate")
    assert check is not None
    passed, _reason = check(tmp_path)
    assert not passed


def test_a_gate_failure_integrate_task_behind_the_initiative_tip_runs_the_level_checks(tmp_path: Path) -> None:
    store = _store()
    _file_integrate_row(store, [])
    check = epic_branches._merge_checks(_level_ctx(tmp_path, store, initiative_ahead=True), "integrate")
    assert check is not None
    passed, _reason = check(tmp_path)
    assert not passed


def test_a_store_that_cannot_be_read_fails_the_scan_naming_the_error_and_scans_no_file(tmp_path: Path) -> None:
    tree = _tree_quoting_a_block(tmp_path)
    check = epic_branches._merge_checks(_ctx(tmp_path, None), "integrate")
    assert check is not None
    passed, reason = check(tree)
    assert not passed and reason.startswith("cannot read the integrate conflict paths: StoreMissing"), reason
    assert "quoted.md" not in reason and "shared.md" not in reason
