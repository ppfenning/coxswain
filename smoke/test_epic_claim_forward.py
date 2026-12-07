"""A phase claimed after its parent moved builds on a base that holds the move, through the installed `cox` command.

`cox route launch epic` runs two phases, p1 then p2. While p1's checks run, another initiative lands `moved.md` on
origin's main. The run took its parent forward once, at its start, before that. Claiming p2 takes it forward again,
so p2's branch holds `moved.md`. Only the model is scripted; git, the cartridge's checks and the store are real.
"""

from __future__ import annotations

import json

import pytest

from smoke import plan
from smoke.conftest import TEAM
from smoke.test_harness_launch import INITIATIVE, _launched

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
    cartridge_path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(cartridge_path.read_text(encoding="utf-8"))
    cartridge["landing_areas"]["checks"] = [
        {"name": "lane-probe", "cmd": f"command -v {plan.LANE_PROBE}"},
        {"name": "main-moves", "cmd": LAND_ON_MAIN.format(marker=marker, origin=repo.origin, scratch=sandbox.home / "other-clone", moved=MOVED)},
    ]
    cartridge_path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")

    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship two notes."))
    for task, phase, needs in (("t1", "p1", ""), ("t2", "p2", "[t1]")):
        fields = {"id": task, "title": f"Add note {task}", "state": "ready", "phase": phase, "repo": "app",
                  **({"needs": needs} if needs else {})}
        sandbox.write(f"work/{INITIATIVE}/{phase}/{task}.md", plan.work_item_text(fields, f"Add notes/{task}.txt."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr

    answers = plan.scripted_epic_responses(plan.new_file_patch("notes/t1.txt", "ok"), ["notes/t1.txt"])
    for task in ("t1", "t2"):
        patch = plan.new_file_patch(f"notes/{task}.txt", "ok")
        answers[f"build@{task}"] = {"patch": patch, "summary": "built", "files_touched": [f"notes/{task}.txt"], "commands_run": []}
    launchable.scripted(answers)

    log = _launched(sandbox, "ship-1")

    assert "2 phase(s) complete, 0 partial, 0 blocked" in log, log[-3000:]
    assert marker.exists(), "origin's main did not move during the run"
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p2:{MOVED}") == "moved"
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p2:notes/t2.txt") == "ok"
