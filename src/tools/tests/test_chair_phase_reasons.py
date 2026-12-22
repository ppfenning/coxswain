from datetime import UTC, datetime

from agent_tools.chair_phase_reason import phase_row_reason, phase_withheld
from agent_tools.chair_plan import plan_tick
from tests.test_chair_plan import _facts, _unstarted

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
WAITS = "waits for a phase worker"
FAILED = {"phase": "p1", "state": "failed", "finished_at": "2026-12-01T09:30:00Z", "outcome": "failed"}
EARLIER_FAILED = {"phase": "p0", "state": "failed", "finished_at": "2026-11-28T23:59:00Z", "outcome": "failed"}
QUARANTINED = {"phase": "p2", "state": "quarantined", "finished_at": "2026-12-02T10:00:00Z", "outcome": ""}
READY = {"phase": "p3", "state": "ready", "finished_at": "", "outcome": ""}
WAITING = {**READY, "state": "waiting"}
CLAIMED = {**READY, "state": "claimed"}
FAILED_TEXT = "phase p1 finished failed 2026-12-01: the operator decides (cox worker reopen)"


def _initiative(iid: str, *rows: dict) -> dict:
    return {**_unstarted(iid), "lane_model": "phase", **({"phase_rows": list(rows)} if rows else {})}


def _reasons(*rows: dict) -> dict[str, str]:
    actions = plan_tick(_facts(initiatives=[_initiative("a", *rows)]), NOW)
    return {a["initiative"]: a["reason"] for a in actions if a["kind"] == "unlaunched"}


def test_a_ready_or_waiting_row_keeps_the_waiting_reason():
    assert phase_row_reason([READY]) == WAITS
    assert phase_row_reason([FAILED, READY]) == WAITS
    assert phase_row_reason([QUARANTINED, WAITING]) == WAITS


def test_a_failed_phase_with_no_live_row_names_the_phase_and_the_date():
    assert phase_row_reason([FAILED]) == FAILED_TEXT
    assert phase_row_reason([FAILED, QUARANTINED]) == FAILED_TEXT


def test_several_failed_phases_name_the_one_finished_earliest():
    assert phase_row_reason([FAILED, EARLIER_FAILED]) == (
        "phase p0 finished failed 2026-11-28: the operator decides (cox worker reopen)"
    )


def test_a_quarantined_phase_with_nothing_failed_or_live_is_named():
    assert phase_row_reason([QUARANTINED]) == "phase p2 quarantined"


def test_a_claimed_row_keeps_the_waiting_reason_over_a_failed_one():
    assert phase_row_reason([FAILED, CLAIMED]) == WAITS
    assert phase_row_reason([QUARANTINED, CLAIMED]) == WAITS
    assert phase_row_reason([CLAIMED]) == WAITS


def test_no_phase_rows_keeps_the_waiting_reason():
    assert phase_row_reason([]) == WAITS
    assert phase_withheld([_initiative("a")]) == {WAITS: frozenset({"a"})}


def test_each_initiative_sits_in_one_set_and_the_union_is_every_id():
    initiatives = [_initiative("a", FAILED), _initiative("b", READY), _initiative("c", QUARANTINED), _initiative("d")]
    by_reason = phase_withheld(initiatives)
    assert by_reason == {
        FAILED_TEXT: frozenset({"a"}),
        WAITS: frozenset({"b", "d"}),
        "phase p2 quarantined": frozenset({"c"}),
    }
    assert frozenset().union(*by_reason.values()) == frozenset({"a", "b", "c", "d"})


def test_the_planner_reports_the_failed_phase_the_date_and_the_operator_hint():
    assert _reasons(FAILED) == {"a": FAILED_TEXT}


def test_the_planner_still_reports_waiting_for_a_ready_row():
    assert _reasons(FAILED, READY) == {"a": WAITS}


def test_the_planner_reports_a_quarantined_only_phase():
    assert _reasons(QUARANTINED) == {"a": "phase p2 quarantined"}


def test_the_planner_reports_waiting_with_no_phase_rows():
    assert _reasons() == {"a": WAITS}
