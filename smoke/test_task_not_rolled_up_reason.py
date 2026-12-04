"""A phase that fails on a task no run rolled up says why: the task's own last failed step, from the real store.

A single-task phase once spent its three attempts and failed with only "tasks not rolled up: <task>", so a builder
failure could not be told from a harness fault without the run logs. Here a failed build step is written to a real
Postgres store and read back as the ended run's task rows (`store_phases.run_task_rows`), which `worker.lane_facts` and
`worker.lane_verdict` turn into the phase's failed reason, under the installed interpreter.
"""

import json

READ = """import json
from agent_tools import worker
from harness import store_phases
from harness.store_migrate import open_store
from harness.store_steps import put_step, step_row

AT = "2026-12-03T00:00:00Z"
conn = open_store({url!r}, AT)
try:
    put_step(conn, step_row(run_id="ship.p1-1", step="task/t1/build/0", initiative="ship", phase="p1", task_id="t1",
                            kind="build", round_=0, ok=False, verdict="failed",
                            result={{"error": "node 'build' patch_empty: the builder returned no patch"}}, finished_at=AT))
    ran = store_phases.run_task_rows(conn, "ship", "p1", "ship.p1-1")
finally:
    conn.close()
items = [{{"kind": "task", "task_id": "t1", "phase": "p1", "state": "ready"}}]
facts = worker.lane_facts(items, [], "p1", None, [], "ship.p1-1", run_rows=ran)
claim = store_phases.Claim("ship", "p1", 1, AT, {{"attempts": 3}})
verdict = worker.lane_verdict(claim, facts)
print(json.dumps({{"outcome": verdict.outcome, "reason": verdict.reason}}))
"""


def test_a_phase_whose_task_did_not_roll_up_fails_with_the_task_s_last_failed_step(sandbox):
    said = sandbox.python_json(READ.format(url=sandbox.store_url))
    assert said == {
        "outcome": "failed",
        "reason": "3 attempt(s), the last: tasks not rolled up: t1: build failed: "
                  "node 'build' patch_empty: the builder returned no patch",
    }, json.dumps(said)
