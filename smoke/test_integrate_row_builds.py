"""An initiative sent back to build in its `integrate` phase is claimed by the real worker and builds, instead of
finishing failed with `routing: <initiative> has no phase integrate` (exit 2), a phase no decomposed ticket names.

The machine is `test_phase_lane.py`'s (`lane_machine`): the chair's tick has queued the initiative's phase row. The test
moves that row to the `integrate` phase, as the lander files its own, writes the initiative's landing record in the
`conflicted` state, and runs `cox worker once`. The row is claimed and launched; what it must not do is fail on the
routing refusal. What the build then finds to do is not asserted: no integrate task is scripted.
"""

from __future__ import annotations

from smoke import test_phase_lane as lanes
from smoke.test_phase_lane import INITIATIVE, PHASE, Worker, _owner

lane_machine = lanes.lane_machine  # the machine this test requests, as a fixture of this module too

LEASE_S = 48  # `--lease-s`: harness.phase_pick.MIN_LEASE_S
NO_PHASE = f"{INITIATIVE} has no phase integrate"


def _conflict_the_landing_record(sandbox) -> None:
    """The landing record of the initiative, written through the lander's own store connection, in the conflicted state."""
    done = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from core import landing_record as lr; "
        "from harness import landing_store as ls; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); now = '2026-01-01T00:00:00Z'; "
        f"record = lr.new_record({INITIATIVE!r}, repo='app', branch='init/{INITIATIVE}', parent='main', base_sha='0' * 40, now=now); "
        "ls.put_record(conn, lr.with_state(record, 'conflicted', now, error='the parent conflicts')); "
        f"print(json.dumps(ls.get_record(conn, {INITIATIVE!r})['state']))")
    assert done == "conflicted", done


def test_a_conflicted_initiatives_integrate_row_is_claimed_and_launched_not_refused_for_having_no_such_phase(lane_machine):
    sandbox, _, name, env, _, _ = lane_machine
    _conflict_the_landing_record(sandbox)
    moved = _owner(sandbox, "UPDATE phase_queue SET phase = 'integrate' WHERE initiative = %s AND phase = %s",
                   args=(INITIATIVE, PHASE))[0]
    assert moved == 1, moved
    worker = Worker(sandbox, env, "once", "--name", name, "--lease-s", str(LEASE_S))
    try:
        worker.proc.wait(timeout=300)
    finally:
        worker.kill()
    said = worker.said()
    [row] = _owner(sandbox, "SELECT state, reason FROM phase_queue WHERE initiative = %s AND phase = 'integrate'",
                   args=(INITIATIVE,))[0]
    assert f"claimed {INITIATIVE}/integrate" in said, said
    assert NO_PHASE not in said and NO_PHASE not in str(row[1]), (row, said)
