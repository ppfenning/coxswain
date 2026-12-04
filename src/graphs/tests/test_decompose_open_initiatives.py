from __future__ import annotations

import pytest

from graphs.delivery import initiative_decompose
from graphs.delivery.open_initiatives import (
    deterministic_needs,
    foreign_need_ids,
    open_rows,
    render_open_initiatives,
)
from runner import ScriptedRunner

INSTALLER = "deploy/worker-installer.sh"
TREE = [{"repo": "r", "path": "src/app.py"}, {"repo": "r", "path": "deploy/README.md"}]


def row(initiative: str, tasks: list[dict]) -> dict:
    return {"id": initiative, "title": f"title of {initiative}", "phases": ["p1"], "tasks": tasks}


def other(id_: str, state: str, surfaces: list[str]) -> dict:
    return {"id": id_, "phase": "p1", "state": state, "surfaces": surfaces}


ROWS = [
    row(
        "alpha",
        [
            other("alpha-t1", "planned", [f"{INSTALLER} (new)", "src/a.py"]),
            other("alpha-t2", "done", ["src/done.py (new)"]),
            other("alpha-t3", "dropped", ["src/dropped.py (new)"]),
        ],
    ),
    row("gone", [other("gone-t1", "done", ["src/gone.py (new)"])]),
]
OPEN = open_rows(ROWS)


def plan_task(id_: str, surfaces: list[str], needs: list[str] | None = None) -> dict:
    return {"id": id_, "phase": "p1", "title": id_, "body": "b", "surfaces": surfaces, "needs": needs or []}


def test_open_rows_keep_only_live_tasks_and_drop_a_closed_initiative() -> None:
    got = open_rows(ROWS)
    assert [r["id"] for r in got] == ["alpha"]
    assert [t["id"] for t in got[0]["tasks"]] == ["alpha-t1"]


def test_foreign_need_ids_are_the_live_task_ids() -> None:
    assert foreign_need_ids(OPEN) == frozenset({"alpha-t1"})


def test_the_section_names_each_initiative_task_and_added_surface() -> None:
    assert render_open_initiatives(OPEN) == (
        "Other open initiatives (work in flight, not yet landed):\n"
        "alpha: title of alpha\n"
        f"  - alpha-t1: {INSTALLER} (added), src/a.py"
    )
    assert render_open_initiatives([]) == ""


def test_a_task_naming_a_file_another_initiative_adds_gains_its_task_as_a_need() -> None:
    got = deterministic_needs([plan_task("b1", [INSTALLER]), plan_task("b2", ["src/other.py"])], OPEN, "beta")
    assert [t["needs"] for t in got] == [["alpha-t1"], []]


def test_a_new_marked_surface_in_the_plan_matches_and_a_repeat_adds_nothing() -> None:
    once = deterministic_needs([plan_task("b1", [f"{INSTALLER} (new)"])], OPEN, "beta")
    assert once[0]["needs"] == ["alpha-t1"]
    assert deterministic_needs(once, OPEN, "beta") == once


def test_a_need_the_model_already_wrote_is_not_repeated() -> None:
    got = deterministic_needs([plan_task("b1", [INSTALLER], ["alpha-t1"])], OPEN, "beta")
    assert got[0]["needs"] == ["alpha-t1"]


def test_a_done_or_dropped_task_never_becomes_a_need() -> None:
    got = deterministic_needs([plan_task("b1", ["src/done.py", "src/dropped.py", "src/gone.py"])], OPEN, "beta")
    assert got[0]["needs"] == []


def test_a_task_of_the_initiative_being_planned_never_becomes_a_need() -> None:
    assert deterministic_needs([plan_task("b1", [INSTALLER])], OPEN, "alpha")[0]["needs"] == []
    prefixed = open_rows([row("elsewhere", [other("alpha-t9", "planned", [f"{INSTALLER} (new)"])])])
    assert deterministic_needs([plan_task("b1", [INSTALLER])], prefixed, "alpha")[0]["needs"] == []


@pytest.fixture
def cart(cartridge) -> dict:
    cartridge["skills"]["decompose"] = "acme-skills:decompose"
    cartridge["work_routing"] = {"states": {"active": "work", "planned": "work", "future": "backlog"}}
    cartridge["write_kinds"]["item_create"] = {"risk": "low", "ramp": "deferred"}
    cartridge["write_kinds"]["state_move"] = {"risk": "low", "ramp": "deferred"}
    return cartridge


def decompose(cart: dict, tasks: list[dict], *, rows=None, challenge=None, **extra) -> dict:
    responses: dict = {"decompose": {"phases": [{"id": "p1", "goal": "g"}], "tasks": tasks}}
    if challenge is not None:
        cart["skills"]["review_adversary"] = "acme-skills:review-adversary"
        responses["review_adversary"] = challenge
    args = {"run_id": "r", "date": "d", "idea": "x", "cartridge": cart, "tree": TREE, **extra}
    if rows is not None:
        args["open_initiatives"] = rows
    return initiative_decompose.run(args, ScriptedRunner(responses))


def by_id(result: dict, id_: str) -> dict:
    return next(t for t in result["tasks"] if t["id"] == id_)


def test_the_run_records_a_need_on_the_task_that_adds_the_file_it_edits(cart) -> None:
    tasks = [plan_task("a", ["src/app.py"]), plan_task("b", [INSTALLER])]
    result = decompose(cart, tasks, rows=ROWS, initiative_id="beta")
    assert by_id(result, "beta-b")["needs"] == ["alpha-t1"]
    assert by_id(result, "beta-b")["needs_dropped"] == []
    assert by_id(result, "beta-a")["needs"] == []


def test_a_run_without_open_initiatives_yields_the_same_plan(cart) -> None:
    tasks = [plan_task("a", ["src/app.py"]), plan_task("b", [INSTALLER], ["a"])]
    bare = decompose(cart, tasks)
    assert decompose(cart, tasks, rows=[]) == bare
    assert by_id(bare, "b")["needs"] == ["a"]


def test_a_closed_task_of_another_initiative_adds_no_need_in_the_run(cart) -> None:
    tasks = [plan_task("b", ["src/done.py", "src/dropped.py"])]
    result = decompose(cart, tasks, rows=ROWS, initiative_id="beta")
    assert by_id(result, "beta-b")["needs"] == []


def test_a_foreign_need_the_model_wrote_is_kept_and_an_unknown_one_is_dropped(cart) -> None:
    tasks = [plan_task("b", ["src/app.py"], ["alpha-t1", "alpha-t2", "ghost-t1"])]
    result = decompose(cart, tasks, rows=ROWS, initiative_id="beta")
    assert by_id(result, "beta-b")["needs"] == ["alpha-t1"]
    assert by_id(result, "beta-b")["needs_dropped"] == ["beta-alpha-t2", "beta-ghost-t1"]


def test_the_graph_drops_its_own_initiative_from_the_rows_it_is_handed(cart) -> None:
    tasks = [plan_task("b", [INSTALLER], ["alpha-t1"])]
    result = decompose(cart, tasks, rows=ROWS, initiative_id="alpha")
    assert by_id(result, "alpha-b")["needs"] == []


def test_the_adversary_cannot_strip_a_kept_foreign_need(cart) -> None:
    challenge = {
        "spurious_edges": [{"task": "b", "needs": "alpha-t1", "why_not_real": "x"}],
        "missing_edges": [],
        "verdict": "revise",
        "summary": "s",
    }
    tasks = [plan_task("b", [INSTALLER], ["alpha-t1"])]
    result = decompose(cart, tasks, rows=ROWS, challenge=challenge)
    assert by_id(result, "b")["needs"] == ["alpha-t1"]


def test_an_ordinal_run_keeps_a_foreign_id_unprefixed(cart) -> None:
    tasks = [plan_task("t1", ["src/app.py"], ["alpha-t1"])]
    result = decompose(cart, tasks, rows=ROWS, initiative_id="beta", task_ids="ordinal")
    assert by_id(result, "beta-t1")["needs"] == ["alpha-t1"]
