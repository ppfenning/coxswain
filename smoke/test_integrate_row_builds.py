"""A conflicted initiative's `integrate` row is claimed by the real worker and builds its integrate task, instead of
finishing failed with `routing: <initiative> has no phase integrate` (exit 2), a phase no decomposed ticket names.

The machine is `test_phase_lane.py`'s (`lane_machine`): the chair's tick has queued the initiative's phase row. The test
moves that row to the `integrate` phase, as the lander files its own, writes the initiative's landing record in the
`conflicted` state, files the integrate task as the lander does (a work file and a store row), and runs `cox worker
once`. The task's scripted build must land as a commit on the integrate branch, on origin, and the row must finish.
"""

from __future__ import annotations

from smoke import plan
from smoke import test_phase_lane as lanes
from smoke.test_phase_lane import INIT, INITIATIVE, PHASE, Worker, _answers, _owner

lane_machine = lanes.lane_machine  # the machine this test requests, as a fixture of this module too

LEASE_S = 48  # `--lease-s`: harness.phase_pick.MIN_LEASE_S
INTEGRATE = "integrate"
INTEGRATE_BRANCH = f"epic/{INITIATIVE}/{INTEGRATE}"
TASK = "ti"
NO_PHASE = f"{INITIATIVE} has no phase {INTEGRATE}"


def _conflict_the_landing_record(sandbox) -> None:
    """The landing record of the initiative, written through the lander's own store connection, in the conflicted state."""
    done = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from core import landing_record as lr; "
        "from harness import landing_store as ls; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); now = '2026-01-01T00:00:00Z'; "
        f"record = lr.new_record({INITIATIVE!r}, repo='app', branch='{INIT}', parent='main', base_sha='0' * 40, now=now); "
        "ls.put_record(conn, lr.with_state(record, 'conflicted', now, error='the parent conflicts')); "
        f"print(json.dumps(ls.get_record(conn, {INITIATIVE!r})['state']))")
    assert done == "conflicted", done


def _file_the_integrate_task(sandbox, launchable) -> None:
    """The integrate task as the lander's `file_rectify` writes it: a ready task of phase `integrate`, in the store."""
    fields = {"id": TASK, "title": "Integrate with main: resolve the conflicts", "state": "ready", "phase": INTEGRATE,
              "repo": "app"}
    sandbox.write(f"work/{INITIATIVE}/{INTEGRATE}/{TASK}.md", plan.work_item_text(fields, f"Add notes/{TASK}.txt."))
    title, body = fields["title"], f"Add notes/{TASK}.txt."
    filed = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import store_queue; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        f"store_queue.upsert(conn, {{'kind': 'task', 'initiative': {INITIATIVE!r}, 'task_id': {TASK!r}, 'phase': {INTEGRATE!r}, "
        f"'state': 'ready', 'needs': [], 'surfaces': [], 'title': {title!r}, 'body': {body!r}, "
        f"'extra': {{'id': {TASK!r}, 'phase': {INTEGRATE!r}}}, 'updated_at': lander_ports.now_stamp(), 'updated_by': 'smoke'}}); "
        "print(json.dumps('filed'))")
    assert filed == "filed", filed
    launchable.scripted(_answers({TASK: 1}))  # `build@ti`, and the phase reviewer's approval


def _queue_the_row_as_integrate(sandbox) -> None:
    moved = _owner(sandbox, "UPDATE phase_queue SET phase = %s WHERE initiative = %s AND phase = %s",
                   args=(INTEGRATE, INITIATIVE, PHASE))[0]
    assert moved == 1, moved


def _run_the_worker_once(sandbox, env, name) -> str:
    worker = Worker(sandbox, env, "once", "--name", name, "--lease-s", str(LEASE_S))
    try:
        worker.proc.wait(timeout=300)
    finally:
        worker.kill()
    return worker.said()


def _integrate_row(sandbox) -> list:
    [rows] = _owner(sandbox, "SELECT state, outcome, reason FROM phase_queue WHERE initiative = %s AND phase = %s",
                    args=(INITIATIVE, INTEGRATE))
    return rows[0]


def test_a_conflicted_initiatives_integrate_task_builds_on_the_integrate_branch(lane_machine):
    sandbox, repo, name, env, _, launchable = lane_machine
    _conflict_the_landing_record(sandbox)
    _file_the_integrate_task(sandbox, launchable)
    _queue_the_row_as_integrate(sandbox)
    said = _run_the_worker_once(sandbox, env, name)
    row = _integrate_row(sandbox)
    assert f"claimed {INITIATIVE}/{INTEGRATE}" in said and NO_PHASE not in said, said
    assert row[:2] == ["finished", "approved"], (row, said)
    assert sandbox.git(repo.origin, "branch", "--list", INTEGRATE_BRANCH), said
    built = sandbox.git(repo.origin, "log", "--format=%(trailers:key=Cox-Task,valueonly,separator=)",
                        f"{INIT}..{INTEGRATE_BRANCH}")
    assert built.split() == [TASK], (built, row, said)


def test_an_integrate_row_with_no_integrate_task_filed_still_passes_the_router_for_a_conflicted_initiative(lane_machine):
    sandbox, repo, name, env, _, _ = lane_machine
    _conflict_the_landing_record(sandbox)
    _queue_the_row_as_integrate(sandbox)
    said = _run_the_worker_once(sandbox, env, name)
    row = _integrate_row(sandbox)
    assert NO_PHASE not in said and NO_PHASE not in str(row[2]), (row, said)
    assert f"claimed {INITIATIVE}/{INTEGRATE}" in said, said
