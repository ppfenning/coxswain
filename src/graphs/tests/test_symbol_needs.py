from __future__ import annotations

import pytest

from graphs.delivery import initiative_decompose
from graphs.delivery.symbol_needs import added_names, main_names, names_in, needed_initiatives, with_symbol_needs
from runner import ScriptedRunner

TREE = [{"repo": "r", "path": "src/app.py"}, {"repo": "r", "path": "deploy/README.md"}]
ROWS = [
    {
        "id": "alpha",
        "title": "alpha",
        "tasks": [{"id": "alpha-t1", "phase": "p1", "state": "planned", "surfaces": ["src/a.py (new)"]}],
    }
]


def test_a_name_no_branch_adds_yields_nothing() -> None:
    assert needed_initiatives({"KEPT_CAUSES"}, set(), {"alpha": {"OTHER"}}) == {}


def test_a_name_already_on_main_yields_nothing() -> None:
    assert needed_initiatives({"KEPT_CAUSES"}, {"KEPT_CAUSES"}, {"alpha": {"KEPT_CAUSES"}}) == {}


def test_a_name_the_bodies_do_not_use_yields_nothing() -> None:
    assert needed_initiatives({"x"}, set(), {"alpha": {"KEPT_CAUSES"}}) == {}


def test_a_name_two_branches_add_goes_to_the_id_that_sorts_first() -> None:
    added = {"beta": {"KEPT_CAUSES"}, "alpha": {"KEPT_CAUSES"}}
    assert needed_initiatives({"KEPT_CAUSES"}, set(), added) == {"alpha": ["KEPT_CAUSES"]}


def test_names_come_back_sorted_per_initiative() -> None:
    added = {"alpha": {"b_name", "a_name"}, "beta": {"c_name"}}
    got = needed_initiatives({"b_name", "a_name", "c_name"}, set(), added)
    assert got == {"alpha": ["a_name", "b_name"], "beta": ["c_name"]}


DIFF = (
    "diff --git a/src/kept.py b/src/kept.py\n"
    "--- /dev/null\n"
    "+++ b/src/kept.py\n"
    "@@ -0,0 +1 @@\n"
    "+KEPT_CAUSES = 1\n"
    " CONTEXT_ONLY = 2\n"
    "-REMOVED_ONLY = 3\n"
)


def test_added_names_are_the_plus_lines_and_the_changed_paths() -> None:
    got = added_names(DIFF)
    assert {"KEPT_CAUSES", "src/kept.py"} <= got
    assert not got & {"CONTEXT_ONLY", "REMOVED_ONLY"}


def test_names_in_reads_identifiers_and_paths() -> None:
    assert {"KEPT_CAUSES", "src/a.py"} <= names_in("Use KEPT_CAUSES in src/a.py.")


def test_main_names_are_a_tracked_path_or_a_name_in_tracked_text() -> None:
    got = main_names({"src/app.py", "SEEN", "MISSING"}, ["src/app.py"], ["x = SEEN"])
    assert got == {"src/app.py", "SEEN"}


def test_only_first_phase_tasks_gain_the_need_and_the_reason() -> None:
    tasks = [{"id": "b-a", "phase": "p1", "needs": []}, {"id": "b-b", "phase": "p2", "needs": []}]
    got = with_symbol_needs(tasks, ROWS, {"alpha": ["KEPT_CAUSES"]}, "p1")
    assert got[0]["needs"] == ["alpha-t1"]
    assert got[0]["lint"] == ["symbol need: KEPT_CAUSES (added by alpha)"]
    assert got[1] == tasks[1]
    assert with_symbol_needs(got, ROWS, {"alpha": ["KEPT_CAUSES"]}, "p1")[0]["needs"] == ["alpha-t1"]


@pytest.fixture
def cart(cartridge) -> dict:
    cartridge["skills"]["decompose"] = "acme-skills:decompose"
    cartridge["work_routing"] = {"states": {"active": "work", "planned": "work", "future": "backlog"}}
    cartridge["write_kinds"]["item_create"] = {"risk": "low", "ramp": "deferred"}
    cartridge["write_kinds"]["state_move"] = {"risk": "low", "ramp": "deferred"}
    return cartridge


def decompose(cart: dict, idea: str, **extra) -> dict:
    tasks = [
        {"id": "a", "phase": "p1", "title": "a", "body": "b", "surfaces": ["src/app.py"], "needs": []},
        {"id": "b", "phase": "p2", "title": "b", "body": "b", "surfaces": ["deploy/README.md"], "needs": []},
    ]
    phases = [{"id": "p1", "goal": "g"}, {"id": "p2", "goal": "g"}]
    responses = {"decompose": {"phases": phases, "tasks": tasks}}
    args = {"run_id": "r", "date": "d", "idea": idea, "cartridge": cart, "tree": TREE, "initiative_id": "beta", **extra}
    return initiative_decompose.run(args, ScriptedRunner(responses))


def by_id(result: dict, id_: str) -> dict:
    return next(t for t in result["tasks"] if t["id"] == id_)


def test_the_run_records_a_need_on_the_initiative_that_adds_the_symbol(cart) -> None:
    result = decompose(cart, "Keep KEPT_CAUSES.", open_initiatives=ROWS, branch_added={"alpha": ["KEPT_CAUSES"]})
    assert by_id(result, "beta-a")["needs"] == ["alpha-t1"]
    assert "symbol need: KEPT_CAUSES (added by alpha)" in by_id(result, "beta-a")["lint"]
    assert by_id(result, "beta-b")["needs"] == []


def test_the_run_records_none_for_a_name_on_main_or_without_branch_added(cart) -> None:
    on_main = decompose(cart, "Edit src/app.py.", open_initiatives=ROWS, branch_added={"alpha": ["src/app.py"]})
    assert by_id(on_main, "beta-a")["needs"] == []
    bare = decompose(cart, "Keep KEPT_CAUSES.", open_initiatives=ROWS)
    assert by_id(bare, "beta-a")["needs"] == []
