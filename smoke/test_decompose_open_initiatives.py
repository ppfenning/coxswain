"""Entry point: `shell.py decompose`, which `cox run decompose` reaches, fills `open_initiatives` from the store's real rows.

The first initiative is filed through the installed `cox route import`. The decompose run then reads it back through
`cli_run_graph`, with the scripted runner standing in for the model only, and a second initiative's task that edits the
file the first adds must come out carrying a need on the first's task. A queue row that lost `surfaces` or its `(new)`
marker, or a run that never passes the rows to the graph, fails here.
"""

import json

from smoke import plan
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


def test_a_decompose_run_gives_the_task_that_edits_another_initiatives_new_file_a_need_on_it(launchable):
    sandbox = launchable.sandbox
    sandbox.write("work/alpha/p1/alpha-t1.md", plan.work_item_text(FIRST, "Add the installer"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    _decompose_ready(launchable)
    result = sandbox.home / "decompose.result.json"
    argv = [str(sandbox.install.python), str(sandbox.install.root / "shell.py"), "decompose", *launchable.harness_flags(),
            "--run-id", "dec-1", "--idea", "Edit the installer to carry the names", "--initiative-id", "beta",
            "--task-ids", "ordinal", "--scripted", str(launchable.scripted(ANSWERS)), "--result-out", str(result)]
    done = launchable.run(argv, cwd=sandbox.workspace, repo=sandbox.workspace, run_id="dec-1")
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    (task,) = json.loads(result.read_text(encoding="utf-8"))["tasks"]
    assert (task["id"], task["needs"]) == ("beta-b1", ["alpha-t1"])
