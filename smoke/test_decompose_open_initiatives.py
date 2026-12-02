"""Contract: the store's real task rows -> `harness_ports.open_initiatives` -> `deterministic_needs`.

The unit tests of decompose pass literal rows. Here the first initiative is filed through the installed `cox route import`,
the port reads it back through `run_store.read_queue`, and a second initiative's task that names the file the first
adds must come back carrying a need on the first's task. A queue row that lost `surfaces` or its `(new)` marker fails here.
"""

from smoke import plan

INSTALLER = "deploy/installer.sh"
FIRST = {
    "state": "ready",
    "title": "Add the installer",
    "id": "alpha-t1",
    "phase": "p1",
    "repo": "app",
    "surfaces": f'["{INSTALLER} (new)"]',
}

CODE = f"""
import json
from pathlib import Path
from agent_tools import harness_ports
from graphs.delivery.open_initiatives import deterministic_needs

rows = harness_ports.open_initiatives(Path({{runs!r}}))
task = {{{{"id": "beta-b1", "phase": "units", "title": "t", "body": "b", "surfaces": ["{INSTALLER}"], "needs": []}}}}
print(json.dumps({{{{"rows": rows, "needs": deterministic_needs([task], rows, "beta")[0]["needs"]}}}}))
"""


def test_the_port_reads_the_first_initiatives_added_surface_and_the_second_task_needs_it(sandbox):
    sandbox.write("work/alpha/p1/alpha-t1.md", plan.work_item_text(FIRST, "Add the installer"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    got = sandbox.python_json(CODE.format(runs=str(sandbox.workspace / "runs")))
    (alpha,) = got["rows"]
    assert alpha["id"] == "alpha"
    assert [(t["id"], t["state"], t["surfaces"]) for t in alpha["tasks"]] == [
        ("alpha-t1", "ready", [f"{INSTALLER} (new)"])
    ]
    assert got["needs"] == ["alpha-t1"]
