"""A phase whose task needs a task of another initiative is queued only once that task is done."""

from agent_tools import chair_phase_queue
from agent_tools.chair_facts import initiative_facts


def _row(initiative: str, task: str, state: str, needs: list[str] | None = None) -> dict:
    return {
        "initiative": initiative,
        "id": task,
        "phase": "p1",
        "state": state,
        "surfaces": [],
        "needs": needs or [],
        "requires": [],
        "merged": False,
    }


def _queued(alpha_state: str) -> list[tuple[str, str]]:
    """Beta's (initiative, phase) the chair wants queued when alpha's task, which beta's task needs, is in `alpha_state`."""
    items = [_row("alpha", "alpha-t1", alpha_state), _row("beta", "beta-t1", "ready", ["alpha-t1"])]
    docket = {
        "initiatives": [
            {"id": i, "started": False, "ready_tasks": [], "landed": [], "lane_model": "phase"}
            for i in ("alpha", "beta")
        ]
    }
    by_initiative = {i: [r for r in items if r["initiative"] == i] for i in ("alpha", "beta")}
    states = {str(r["id"]): str(r["state"]) for r in items}
    facts = initiative_facts(docket, set(), rows=by_initiative, task_states=states)
    wanted = chair_phase_queue.rows(facts, lane_prereqs=False)
    return [(str(w["initiative"]), str(w["phase"])) for w in wanted if w["initiative"] == "beta"]


def test_the_phase_is_not_queued_while_the_other_initiatives_task_is_open() -> None:
    assert _queued("ready") == []
    assert _queued("running") == []


def test_the_phase_is_queued_once_the_other_initiatives_task_is_done() -> None:
    assert _queued("done") == [("beta", "p1")]
