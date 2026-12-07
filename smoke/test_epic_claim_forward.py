"""A phase claimed after its parent moved builds on a base that holds the move, through the installed `cox` command.

`cox route launch epic` runs two phases, p1 then p2. While p1's checks run, another initiative lands `moved.md` on
origin's main. The run took its parent forward once, at its start, before that. Claiming p2 takes it forward again,
so p2's branch holds `moved.md`. Only the model is scripted; git, the cartridge's checks and the store are real.
"""

from __future__ import annotations

import pytest

from smoke.test_harness_launch import INITIATIVE, _launched, _scripted_epic

pytest.importorskip("psycopg")

MOVED = "moved.md"
# What another initiative does, once: clone origin, land a commit on main. The marker keeps a second task's check from landing it again.
LAND_ON_MAIN = (
    '[ -e "{marker}" ] || {{ touch "{marker}" && git clone -q "{origin}" "{scratch}" && cd "{scratch}" && '
    'echo moved > {moved} && git add {moved} && git -c user.email=t@invalid -c user.name=t commit -qm moved && '
    "git push -q origin HEAD:main; }}"
)


def test_a_phase_claimed_after_origin_main_moved_builds_on_it(launchable, repo):
    sandbox = launchable.sandbox
    marker = sandbox.home / "moved-main"
    land = LAND_ON_MAIN.format(marker=marker, origin=repo.origin, scratch=sandbox.home / "other-clone", moved=MOVED)
    _scripted_epic(launchable, land, ("t1", "t2"))

    log = _launched(sandbox, "ship-1")

    assert "2 phase(s) complete, 0 partial, 0 blocked" in log, log[-3000:]
    assert marker.exists(), "origin's main did not move during the run"
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p2:{MOVED}") == "moved"
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p2:notes/t2.txt") == "ok"
