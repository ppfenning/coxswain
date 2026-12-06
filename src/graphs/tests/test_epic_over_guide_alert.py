"""A call that finished past its guide reaches the operator as a needs-you note and is never quarantined for cost."""

from __future__ import annotations

from types import SimpleNamespace

from harness.epic_run import OVER_GUIDE_TO, over_guide_notes, tell_over_guide

OVER = {"id": "c1", "role": "build", "task_id": "t1-probe", "cost_usd": 1.5, "ceiling_usd": 0.6, "over_guide": True}
WITHIN = {"id": "c2", "role": "plan", "task_id": "t2-next", "cost_usd": 0.2, "ceiling_usd": 0.6}


def test_an_over_guide_row_gives_one_note_carrying_the_cost_and_the_guide() -> None:
    [(call_id, ref, note)] = over_guide_notes([OVER, WITHIN, OVER], told=())
    assert (call_id, ref) == ("c1", "coxswain://task/t1-probe")
    assert "node 'build' cost $1.50 of guide $0.60" in note


def test_a_call_already_told_gives_no_second_note() -> None:
    assert over_guide_notes([OVER], told={"c1"}) == []


def test_an_over_guide_call_is_told_to_a_person_and_nothing_is_quarantined() -> None:
    sent: list[tuple[str, str, str]] = []
    runner = SimpleNamespace(calls=[OVER, WITHIN])
    told: set[str] = set()

    tell_over_guide(runner, told, send=lambda ref, to, note: sent.append((ref, to, note)) or True)
    tell_over_guide(runner, told, send=lambda ref, to, note: sent.append((ref, to, note)) or True)

    assert [(ref, to) for ref, to, _ in sent] == [("coxswain://task/t1-probe", OVER_GUIDE_TO)]
    assert OVER_GUIDE_TO not in ("chair", "chair-1")
    assert "cost $1.50" in sent[0][2] and "nothing was quarantined for cost" in sent[0][2]
