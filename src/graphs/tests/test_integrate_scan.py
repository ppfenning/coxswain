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


def _ctx(tmp_path: Path, store: Store | None) -> epic.Ctx:
    return epic.Ctx(
        repo=tmp_path, cartridge={}, runner=None, specs={}, run_id="r1", date="2026-12-04", max_parallel=1,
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


def test_a_store_that_cannot_be_read_fails_the_scan_naming_the_error_and_scans_no_file(tmp_path: Path) -> None:
    tree = _tree_quoting_a_block(tmp_path)
    check = epic_branches._merge_checks(_ctx(tmp_path, None), "integrate")
    assert check is not None
    passed, reason = check(tree)
    assert not passed and reason.startswith("cannot read the integrate conflict paths: StoreMissing"), reason
    assert "quoted.md" not in reason and "shared.md" not in reason
