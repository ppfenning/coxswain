from datetime import UTC, datetime

from agent_tools.chair_plan import phase_row_reason, plan_tick
from tests.test_chair_plan import _facts, _unstarted

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
WAITS = "waits for a phase worker"
FAILED = {"phase": "p1", "state": "failed", "finished_at": "2026-12-01T09:30:00Z", "outcome": "failed"}
QUARANTINED = {"phase": "p2", "state": "quarantined", "finished_at": "2026-12-02T10:00:00Z", "outcome": ""}
READY = {"phase": "p3", "state": "ready", "finished_at": "", "outcome": ""}


def _reasons(*rows: dict) -> dict[str, str]:
    phase_initiative = {**_unstarted("a"), "lane_model": "phase", **({"phase_rows": list(rows)} if rows else {})}
    actions = plan_tick(_facts(initiatives=[phase_initiative]), NOW)
    return {a["initiative"]: a["reason"] for a in actions if a["kind"] == "unlaunched"}


def test_the_reason_follows_the_phase_rows():
    failed = "phase p1 finished failed 2026-12-01T09:30:00Z: the operator decides (cox worker reopen)"
    assert phase_row_reason([FAILED]) == failed
    assert phase_row_reason([QUARANTINED]) == "phase p2 quarantined"
    assert phase_row_reason([FAILED, QUARANTINED]) == failed
    assert phase_row_reason([FAILED, READY]) == WAITS
    assert phase_row_reason([QUARANTINED, {**READY, "state": "waiting"}]) == WAITS
    assert phase_row_reason([FAILED, {**READY, "state": "claimed"}]) == WAITS
    assert phase_row_reason([]) == WAITS


def test_a_phase_initiative_whose_only_phase_failed_is_named_failed_with_the_operator_hint():
    assert _reasons(FAILED) == {"a": "phase p1 finished failed 2026-12-01T09:30:00Z: the operator decides (cox worker reopen)"}


def test_a_phase_initiative_with_a_failed_phase_and_a_ready_row_still_waits_for_a_phase_worker():
    assert _reasons(FAILED, READY) == {"a": WAITS}


def test_a_phase_initiative_with_only_a_quarantined_phase_is_named_quarantined():
    assert _reasons(QUARANTINED) == {"a": "phase p2 quarantined"}


def test_a_phase_initiative_with_no_phase_rows_reads_as_it_did():
    assert _reasons() == {"a": WAITS}
