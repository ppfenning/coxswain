"""Entry point: `shell.py decompose`, which `cox run decompose` reaches, fills `open_initiatives` from the work store.

The first initiative is a task file under the workspace's planned landing. The decompose run reads it back through
`cli_run_graph`, with the scripted runner standing in for the model only, and a second initiative's task that edits the
file the first adds must come out carrying a need on the first's task. A task file that lost `surfaces` or its `(new)`
marker, a landing directory the launch does not read, or a run that never passes the rows to the graph fails here.
"""

import json

from smoke import plan
from smoke.conftest import TEAM
from smoke.test_chair_launch_queue import _decompose_ready

INSTALLER = "deploy/installer.sh"
FIRST = {
    "state": "ready",
    "title": "Add the installer",
    "id": "alpha-t1",
    "phase": "p1",
    "repo": "app",
    "surfaces": f'["{INSTALLER} (new)"]',
}
ANSWERS = {
    "decompose": {
        "phases": [{"id": "units", "goal": "units carry the names"}],
        "tasks": [
            {"id": "b1", "phase": "units", "title": "Edit the installer", "body": "Carry the names.", "needs": [],
             "surfaces": [INSTALLER]}
        ],
        "rationale": "one task",
    },
    "review_adversary": {"spurious_edges": [], "missing_edges": [], "verdict": "accept", "summary": "the edge is real"},
}


def _bind_planned_landing(launchable, directory: str) -> None:
    """The team cartridge binds the abstract `planned_work` landing to `directory`, as a real team's cartridge does."""
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    areas = {**cartridge.get("landing_areas", {}), "planned_work": directory}
    path.write_text(json.dumps({**cartridge, "landing_areas": areas}, indent=2) + "\n", encoding="utf-8")


def _decompose_beta(launchable, other: dict[str, str]) -> dict:
    """Run decompose for initiative beta with `other` as alpha's only task; the one task it plans."""
    sandbox = launchable.sandbox
    sandbox.write("work/alpha/p1/alpha-t1.md", plan.work_item_text(other, "Other initiative's task"))
    _decompose_ready(launchable)
    _bind_planned_landing(launchable, "work")
    result = sandbox.home / "decompose.result.json"
    argv = [str(sandbox.install.python), str(sandbox.install.root / "shell.py"), "decompose", *launchable.harness_flags(),
            "--run-id", "dec-1", "--idea", "Edit the installer to carry the names", "--initiative-id", "beta",
            "--task-ids", "ordinal", "--scripted", str(launchable.scripted(ANSWERS)), "--result-out", str(result)]
    done = launchable.run(argv, cwd=sandbox.workspace, repo=sandbox.workspace, run_id="dec-1")
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    (task,) = json.loads(result.read_text(encoding="utf-8"))["tasks"]
    return task


def test_a_decompose_run_gives_the_task_that_edits_another_initiatives_new_file_a_need_on_it(launchable):
    task = _decompose_beta(launchable, FIRST)
    assert (task["id"], task["needs"]) == ("beta-b1", ["alpha-t1"])


def test_a_decompose_run_gives_the_task_that_edits_a_file_a_building_task_changes_a_need_naming_the_file(launchable):
    task = _decompose_beta(launchable, {**FIRST, "state": "in_progress", "surfaces": f'["{INSTALLER}"]'})
    assert (task["id"], task["needs"]) == ("beta-b1", ["alpha-t1"])
    assert f"Cross-initiative need: alpha-t1 also changes {INSTALLER}." in task["body"]


def test_a_decompose_run_adds_no_need_for_a_ready_initiative_touching_the_same_file(launchable):
    task = _decompose_beta(launchable, {**FIRST, "surfaces": f'["{INSTALLER}"]'})
    assert (task["id"], task["needs"]) == ("beta-b1", [])
    assert "Cross-initiative need:" not in task["body"]
