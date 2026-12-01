"""An epic run whose checks need the privacy-check names refuses before any phase builds, end to end.

`cox route launch epic` starts the harness, which calls `run_epic` on a repository whose `.agent-checks` runs the clean
script with `--require-names`. With COXSWAIN_CLEAN_DENY unset the run ends in error, names the variable, and has started
no phase or task and made no worktree. With a usable value it gets past that check and builds.
"""

from dataclasses import replace

import pytest

from smoke.test_harness_launch import INITIATIVE, TASK, _filed, _launched, _responses, _run_row, _steps

psycopg = pytest.importorskip("psycopg")

VARIABLE = "COXSWAIN_CLEAN_DENY"
NAMES = "acme|globex"
RUN = f"{INITIATIVE}-1"


def _needing_names(sandbox, repo) -> None:
    (repo.path / ".agent-checks").write_text("python .github/check_clean.py . --require-names\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "check the privacy names")
    sandbox.git(repo.path, "push", "--quiet", "origin", "main")


def test_the_run_refuses_at_the_start_when_the_names_are_unset(launchable, repo):
    sandbox = launchable.sandbox
    _filed(sandbox)
    _responses(launchable)
    _needing_names(sandbox, repo)
    unset = replace(sandbox, env={k: v for k, v in sandbox.env.items() if k != VARIABLE})
    log = _launched(unset, RUN)

    assert VARIABLE in log, log[-3000:]
    assert "the lane's checks could not run" in log, log[-3000:]
    run = _run_row(sandbox, RUN)
    assert run is not None and run["status"] == "error", run
    assert _steps(sandbox, RUN) == []
    assert not launchable.worktrees.exists() or not any(launchable.worktrees.iterdir())
    listing = sandbox.git(repo.path, "worktree", "list", "--porcelain")
    assert [line for line in listing.splitlines() if line.startswith("worktree ")] == [f"worktree {repo.path}"]
    assert sandbox.git(repo.path, "branch", "--list", f"epic/{INITIATIVE}/*") == ""
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "ready"


def test_a_usable_value_gets_the_run_past_the_check(launchable, repo):
    sandbox = launchable.sandbox
    _filed(sandbox)
    _responses(launchable)
    _needing_names(sandbox, repo)
    shell = replace(sandbox, env={**sandbox.env, VARIABLE: NAMES})
    log = _launched(shell, RUN)

    assert "the lane's checks could not run" not in log, log[-3000:]
    assert _steps(sandbox, RUN), log[-3000:]
