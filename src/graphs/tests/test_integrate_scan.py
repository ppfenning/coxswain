"""The integrate phase's marker scan reads only the paths its conflict task carries, and a store it cannot read fails it.

Pure inputs: a tree of literals and a sqlite store; no stand-in for any of the code's own seams. The last two tests drive
`landing_ops.merge_phase` over a real temp repo with the scan as its `checks`, the entry point that decides the land.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness import epic_branches, landing_ops, store_queue
from harness.store_migrate import open_store
from harness.store_write import Store
from tests.integrate_support import INITIATIVE, git, make_ctx

BLOCK = "<<<<<<< ours\na\n=======\nb\n>>>>>>> theirs\n"
NOW = "2026-12-04T00:00:00Z"


def _store() -> Store:
    return Store(open_store("sqlite:///:memory:", "2026-12-04T00:00:00+00:00"))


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
        "updated_at": NOW, "updated_by": "t",
    })


def test_a_gate_failure_integrate_task_is_not_held_by_a_file_quoting_a_marker_block(tmp_path: Path) -> None:
    store, tree = _store(), _tree_quoting_a_block(tmp_path)
    _file_integrate_row(store, [])
    check = epic_branches._merge_checks(make_ctx(tmp_path, store), "integrate")
    assert check is not None and check(tree) == (True, "")


def test_a_conflict_integrate_task_holds_on_its_own_path_and_names_the_lines(tmp_path: Path) -> None:
    store, tree = _store(), _tree_quoting_a_block(tmp_path)
    _file_integrate_row(store, ["shared.md"])
    check = epic_branches._merge_checks(make_ctx(tmp_path, store), "integrate")
    assert check is not None
    passed, reason = check(tree)
    assert not passed and "shared.md lines 1-5" in reason and "quoted.md" not in reason, reason


def test_an_open_task_reused_for_a_conflict_is_held_on_the_paths_that_conflict_now(tmp_path: Path) -> None:
    store, tree = _store(), _tree_quoting_a_block(tmp_path)
    _file_integrate_row(store, [])  # filed for a gate failure, or before rows named any path
    landing_ops.keep_conflict_paths(store.conn, INITIATIVE, "integrate-rectify", ["shared.md"], "t")
    landing_ops.keep_conflict_paths(store.conn, INITIATIVE, "integrate-rectify", [], "t")
    check = epic_branches._merge_checks(make_ctx(tmp_path, store), "integrate")
    assert check is not None
    passed, reason = check(tree)
    assert not passed and "shared.md lines 1-5" in reason and "quoted.md" not in reason, reason


def test_a_conflicted_file_that_is_not_utf8_is_still_scanned(tmp_path: Path) -> None:
    store, tree = _store(), _tree_quoting_a_block(tmp_path)
    (tree / "latin.txt").write_bytes("café\n".encode("latin-1") + BLOCK.encode())
    subprocess.run(["git", "add", "latin.txt"], cwd=tree, check=True)
    _file_integrate_row(store, ["latin.txt"])
    check = epic_branches._merge_checks(make_ctx(tmp_path, store), "integrate")
    assert check is not None
    passed, reason = check(tree)
    assert not passed and "latin.txt lines 2-6" in reason, reason


def test_a_store_that_cannot_be_read_fails_the_scan_naming_the_error_and_scans_no_file(tmp_path: Path) -> None:
    tree = _tree_quoting_a_block(tmp_path)
    check = epic_branches._merge_checks(make_ctx(tmp_path, None), "integrate")
    assert check is not None
    passed, reason = check(tree)
    assert not passed and reason.startswith("cannot read the integrate conflict paths: StoreMissing"), reason
    assert "quoted.md" not in reason and "shared.md" not in reason


def _built_integrate_phase(tmp_path: Path, store: Store, resolution: str) -> Path:
    """A repo whose integrate branch holds `resolution` in ship.txt, with the phase's record and conflict row filed."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "ship.txt").write_text("base\n", encoding="utf-8")
    git(repo, "add", "ship.txt")
    git(repo, "commit", "-q", "-m", "base")
    record, why = landing_ops.start_record(store.conn, repo, initiative=INITIATIVE, branch="init/x", parent="main",
                                           parent_ref="main", now=NOW)
    assert why == "" and record is not None
    integrate = landing_ops.phase_branch(INITIATIVE, "integrate")
    git(repo, "checkout", "-q", "-b", integrate, "init/x")
    (repo / "ship.txt").write_text(resolution, encoding="utf-8")
    git(repo, "commit", "-q", "-am", "integrate: the resolution")
    git(repo, "checkout", "-q", "main")
    _file_integrate_row(store, ["ship.txt"])
    return repo


def _land_integrate(tmp_path: Path, store: Store, repo: Path) -> landing_ops.PhaseMerge:
    tasks = [{"id": "integrate-rectify", "phase": "integrate", "state": "approved", "needs": []}]
    return landing_ops.merge_phase(
        store.conn, repo, initiative=INITIATIVE, phase="integrate", tasks=tasks, worker="w", now=NOW,
        checks=epic_branches._merge_checks(make_ctx(tmp_path, store, repo), "integrate"),
    )


def test_an_integrate_build_that_leaves_a_marker_block_in_its_conflict_path_holds_the_merge(tmp_path: Path) -> None:
    store = _store()
    repo = _built_integrate_phase(tmp_path, store, BLOCK)
    before = git(repo, "rev-parse", "init/x").strip()
    held = _land_integrate(tmp_path, store, repo)
    assert held.status == "conflicted" and "ship.txt lines 1-5" in held.detail, held
    assert git(repo, "rev-parse", "init/x").strip() == before, "the initiative branch did not move"


def test_an_integrate_build_that_resolves_its_conflict_path_merges(tmp_path: Path) -> None:
    store = _store()
    repo = _built_integrate_phase(tmp_path, store, "a and b\n")
    before = git(repo, "rev-parse", "init/x").strip()
    done = _land_integrate(tmp_path, store, repo)
    assert done.status == "merged", done
    assert git(repo, "rev-parse", "init/x").strip() == done.merge_sha != before
