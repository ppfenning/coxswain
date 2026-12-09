"""`cox route launch epic` fetches the repo's origin through the per-checkout fetch lock.

The unit tests of `agent_tools.git_fetch_lock` call the helper itself. Here the installed `cox` runs against a real
clone whose origin gained a commit, so the routing fetch in `cli_route_launch` -> `base_branch.base_ref` must update
`refs/remotes/origin/main` under `.git/cox-fetch.lock`, as two lanes launching on one host do.
"""

from __future__ import annotations

import pytest

from smoke import plan

pytest.importorskip("psycopg")

INITIATIVE, TASK, NOTE = "ship", "t1", plan.SMOKE_NOTE
LOCK = "cox-fetch.lock"


def _origin_gains_a_commit(sandbox, repo, tmp_path) -> str:
    """Push one commit to the repo's origin from a second clone; the new main tip."""
    other = tmp_path / "other"
    sandbox.git(tmp_path, "clone", "--quiet", str(repo.origin), str(other))
    (other / "later.txt").write_text("later\n", encoding="utf-8")
    sandbox.git(other, "add", "later.txt")
    sandbox.git(other, "commit", "--quiet", "-m", "later")
    sandbox.git(other, "push", "--quiet", "origin", "main")
    return sandbox.git(other, "rev-parse", "HEAD")


def test_cox_route_launch_fetches_origin_under_the_checkouts_fetch_lock(launchable, repo, tmp_path):
    sandbox = launchable.sandbox
    sandbox.file_initiative(INITIATIVE, TASK, "Ship the note.", "Add the note", f"Add {NOTE} holding ok.")
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE]))
    tip = _origin_gains_a_commit(sandbox, repo, tmp_path)
    assert not (repo.path / ".git" / LOCK).exists()

    sandbox.launch_epic(INITIATIVE, "ship-1")

    assert (repo.path / ".git" / LOCK).exists()
    sandbox.git(repo.path, "merge-base", "--is-ancestor", tip, "refs/remotes/origin/main")
