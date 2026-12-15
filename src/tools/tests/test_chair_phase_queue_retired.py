"""The phase-queue planner plans nothing for an initiative whose landing record is retired. Literal inputs only."""

from agent_tools import chair_phase_queue
from core.landing_record import INITIATIVE_STATES
from tests.test_chair_phase_queue import STAMP, _ops, _phase_initiative, _queue, _stored, _task
from tests.test_chair_plan import _facts


def _planned(initiatives, states, rows=()) -> list[tuple[str, str, str]]:
    records = [{"initiative": i, "state": s} for i, s in states.items()]
    queue = {**_queue(rows), "records": records}
    actions = chair_phase_queue.plan({**_facts(initiatives=initiatives), "phase_queue": queue}, STAMP)
    return [op for a in actions if a["kind"] == "queue_phases" for op in _ops(a["changes"])]


def test_the_retired_constant_is_a_landing_record_state():
    assert chair_phase_queue.RETIRED in INITIATIVE_STATES


def test_a_retired_record_with_a_phase_that_has_no_row_plans_no_insert():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]))]
    assert _planned(initiatives, {"ship": "retired"}) == []


def test_the_same_phase_on_a_record_that_is_not_retired_is_still_inserted():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]))]
    assert _planned(initiatives, {"ship": "building"}) == [("insert", "ship", "p1")]
    assert _planned(initiatives, {}) == [("insert", "ship", "p1")]


def test_a_retired_record_whose_finished_row_has_work_again_plans_no_reopen():
    initiatives = [_phase_initiative("ship", ("p1", [_task("t1", "p1")]))]
    rows = [_stored("p1", state="finished", outcome="approved")]
    assert _planned(initiatives, {"ship": "building"}, rows) == [("reopen", "ship", "p1")]
    assert _planned(initiatives, {"ship": "retired"}, rows) == []


def test_a_retired_and_a_live_initiative_in_one_input_plan_only_the_live_one():
    initiatives = [
        _phase_initiative("old", ("p1", [_task("o1", "p1")])),
        _phase_initiative("live", ("p1", [_task("l1", "p1")])),
    ]
    assert _planned(initiatives, {"old": "retired", "live": "building"}) == [("insert", "live", "p1")]
