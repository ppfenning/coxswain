"""A phase retried after a check failure builds on a base that holds what origin's main gained, through the installed `cox`.

`cox route launch epic` runs one phase. One task's first check run lands a file on origin's main from another clone and
fails; the retry's run of that check passes. Taking the parent forward before the retry builds puts the landed file on
the phase branch. When the landed file collides with one an earlier task rolled onto the phase branch, the take-forward
cannot merge and the retry is held, which spends no attempt. Only the model is scripted; git, the checks and the store
are real.
"""

from __future__ import annotations

import json

import pytest

from smoke import plan
from smoke.conftest import TEAM
from smoke.test_harness_launch import INITIATIVE, _launched

pytest.importorskip("psycopg")

# What another initiative does on the check's first run, once: land `{path}` on origin's main, then fail the check.
FAIL_AFTER_MAIN_MOVES = (
    '[ -e notes/{failing}.txt ] || exit 0; '
    '[ -e "{marker}" ] || {{ touch "{marker}" && git clone -q "{origin}" "{scratch}" && cd "{scratch}" && '
    'mkdir -p $(dirname {path}) && echo {text} > {path} && git add {path} && '
    'git -c user.email=t@invalid -c user.name=t commit -qm landed && git push -q origin HEAD:main && exit 1; }}'
)


def _epic(launchable, repo, landed_path: str, landed_text: str, *, failing: str, tasks: tuple[str, ...]) -> None:
    """One task per phase, each needing the one before; only `failing`'s first check run lands the file and fails."""
    sandbox = launchable.sandbox
    cartridge_path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(cartridge_path.read_text(encoding="utf-8"))
    gate = FAIL_AFTER_MAIN_MOVES.format(failing=failing, marker=sandbox.home / "main-moved", origin=repo.origin,
                                        scratch=sandbox.home / "other-clone", path=landed_path, text=landed_text)
    cartridge["landing_areas"]["checks"] = [{"name": "lane-probe", "cmd": f"command -v {plan.LANE_PROBE}"},
                                            {"name": "main-moves", "cmd": gate}]
    cartridge_path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship the notes."))
    for n, (earlier, task) in enumerate(zip(("", *tasks), tasks, strict=False), start=1):
        fields = {"id": task, "title": f"Add note {task}", "state": "ready", "phase": f"p{n}", "repo": "app",
                  **({"needs": f"[{earlier}]"} if earlier else {})}
        sandbox.write(f"work/{INITIATIVE}/p{n}/{task}.md", plan.work_item_text(fields, f"Add notes/{task}.txt."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    answers = plan.scripted_epic_responses(plan.new_file_patch("notes/t1.txt", "ok"), ["notes/t1.txt"])
    for task in tasks:
        patch = plan.new_file_patch(f"notes/{task}.txt", "ok")
        answers[f"build@{task}"] = {"patch": patch, "summary": "built", "files_touched": [f"notes/{task}.txt"], "commands_run": []}
    launchable.scripted(answers)


def test_a_retry_after_origin_main_gained_a_file_builds_on_a_phase_branch_that_holds_it(launchable, repo):
    _epic(launchable, repo, "moved.md", "moved", failing="t1", tasks=("t1",))

    log = _launched(launchable.sandbox, "ship-1")

    assert (launchable.sandbox.home / "main-moved").exists(), "origin's main did not move during the run"
    assert "1 phase(s) complete, 0 partial, 0 blocked" in log, log[-3000:]
    assert launchable.sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:moved.md") == "moved"
    assert launchable.sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:notes/t1.txt") == "ok"


def test_a_retry_whose_parent_gain_collides_with_the_phase_branch_is_held_not_rebuilt(launchable, repo):
    _epic(launchable, repo, "notes/t1.txt", "from main", failing="t2", tasks=("t1", "t2"))

    log = _launched(launchable.sandbox, "ship-1")

    assert (launchable.sandbox.home / "main-moved").exists(), log[-3000:]
    assert "merging main into it conflicts in notes/t1.txt" in log, log[-3000:]
    assert "2 phase(s) complete" not in log and "1 task(s) quarantined" in log, log[-3000:]
    assert launchable.sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:notes/t1.txt") == "ok"
