"""Plain helpers the integrate-phase tests share: a git runner and a bare epic context."""

from __future__ import annotations

import subprocess
from pathlib import Path

from harness import epic
from harness.store_write import Store

INITIATIVE = "demo-initiative"


def git(repo: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=repo, check=check,
                          capture_output=True, text=True)
    return done.stdout


def make_ctx(tmp_path: Path, store: Store | None, repo: Path | None = None) -> epic.Ctx:
    return epic.Ctx(
        repo=repo or tmp_path, cartridge={}, runner=None, specs={}, run_id="r1", date="2026-12-04", max_parallel=1,
        ledger_path=tmp_path / "ledger", provider_profile="p", runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt",
        assume=None, fix_attempts=None, initiative_id=INITIATIVE, default_ref="main", environ={}, store=store,
    )
