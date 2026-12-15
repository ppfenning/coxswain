"""The phase-queue planner plans nothing for an initiative whose landing record is retired. Literal inputs only."""

from agent_tools import chair_phase_queue
from agent_tools.chair_read_phase_queue import landing_states
from core.landing_record import INITIATIVE_STATES
from tests.test_chair_phase_queue import STAMP, _ops, _phase_initiative, _queue, _stored, _task
from tests.test_chair_plan import _facts


def _planned(initiatives, states, rows=()) -> list[tuple[str, str, str]]:
    queue = {**_queue(rows), "landing_states": states}
    actions = chair_phase_queue.plan({**_facts(initiatives=initiatives), "phase_queue": queue}, STAMP)
    return [op for a in actions if a["kind"] == "queue_phases" for op in _ops(a["changes"])]


def test_the_retired_constant_is_a_landing_record_state():
    assert chair_phase_queue.RETIRED in INITIATIVE_STATES


def test_only_the_retired_state_string_is_retired():
    assert chair_phase_queue.is_retired("retired")
    assert not chair_phase_queue.is_retired("building")
    assert not chair_phase_queue.is_retired("")


def test_without_retired_drops_the_retired_initiatives_and_keeps_one_with_no_record():
    initiatives = [_phase_initiative("a"), _phase_initiative("b"), _phase_initiative("c")]
    kept = chair_phase_queue.without_retired(initiatives, {"a": "retired", "b": "building"})
    assert [i["id"] for i in kept] == ["b", "c"]
    assert [i["id"] for i in initiatives] == ["a", "b", "c"], "the argument is not mutated"


def test_landing_states_maps_each_record_to_its_state_and_a_blank_one_to_empty():
    records = [{"initiative": "a", "state": "retired"}, {"initiative": "b", "state": "building"}, {"initiative": "c"}]
    assert landing_states(records) == {"a": "retired", "b": "building", "c": ""}
    assert landing_states([]) == {}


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
