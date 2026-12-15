"""launchable_phases: a phase starts when its parent phases' tasks are all met and one of its tasks is ready."""

import pytest

from agent_tools.chair_phases import _phase_parents, launchable_phases, states_by_id


def row(id, phase, state, needs=(), merged=False):
    return {"id": id, "phase": phase, "state": state, "merged": merged, "needs": list(needs)}


def test_two_independent_ready_phases_give_two_entries():
    items = [row("a1", "p1", "ready"), row("b1", "p2", "ready"), row("b2", "p2", "ready")]
    assert launchable_phases(items, "task") == {"p1": ["a1"], "p2": ["b1", "b2"]}


def test_phases_keep_first_appearance_order():
    items = [row("z1", "pz", "ready"), row("a1", "pa", "ready")]
    assert list(launchable_phases(items, "task")) == ["pz", "pa"]


def test_child_is_absent_while_any_parent_task_is_unmet():
    items = [
        row("a1", "p1", "approved", merged=True),
        row("a2", "p1", "running"),
        row("b1", "p2", "ready", ["a1"]),
    ]
    assert launchable_phases(items, "task") == {}


def test_child_is_present_once_parent_tasks_are_met_even_with_an_unmet_parent_sibling():
    items = [
        row("a1", "p1", "approved", merged=True),
        row("a2", "p1", "dropped"),
        row("s1", "p3", "running"),
        row("b1", "p2", "ready", ["a1"]),
        row("c1", "p4", "ready", ["s1"]),
    ]
    assert launchable_phases(items, "task") == {"p2": ["b1"]}


def test_child_waits_on_every_task_of_the_parent_phase_not_only_the_needed_one():
    items = [row("a1", "p1", "approved", merged=True), row("a2", "p1", "ready"), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(items, "task") == {"p1": ["a2"]}


def test_phase_whose_only_ready_task_has_an_unmet_need_is_omitted():
    items = [row("a1", "p1", "running"), row("a2", "p1", "ready", ["a1"])]
    assert launchable_phases(items, "task") == {}


def test_need_naming_no_row_is_unmet():
    assert launchable_phases([row("a1", "p1", "ready", ["gone"])], "task") == {}


@pytest.mark.parametrize(
    ("foreign", "met"),
    [
        ({"x-t1": "done"}, True),
        ({"x-t1": "dropped"}, True),  # a dropped need is left out, not met
        ({"x-t1": "in_progress"}, False),
        ({"x-t1": "ready"}, False),
        ({}, True),  # no row left: archived or purged after landing
    ],
)
def test_a_foreign_need_holds_unless_that_task_is_done_dropped_or_has_no_row(foreign, met):
    items = [row("a1", "p1", "ready", ["x-t1"])]
    assert launchable_phases(items, "task", foreign) == ({"p1": ["a1"]} if met else {})


def test_a_ready_task_whose_only_need_is_a_dropped_task_of_its_own_rows_is_launchable():
    items = [row("a1", "p1", "ready", ["a0"]), row("a0", "p1", "dropped")]
    assert launchable_phases(items, "task") == {"p1": ["a1"]}


def test_a_dropped_need_is_left_out_and_an_open_need_still_holds_the_task():
    items = [row("a1", "p1", "ready", ["x-t1", "x-t2"])]
    assert launchable_phases(items, "task", {"x-t1": "dropped", "x-t2": "ready"}) == {}


def test_states_by_id_maps_each_id_to_its_state_as_text():
    assert states_by_id([row("a1", "p1", "ready"), {"id": 7, "state": "done"}]) == {"a1": "ready", "7": "done"}


def test_phase_with_no_ready_task_is_omitted():
    assert launchable_phases([row("a1", "p1", "running"), row("a2", "p1", "done")], "task") == {}


def test_land_at_task_treats_an_approved_unmerged_parent_as_unmet():
    items = [row("a1", "p1", "approved"), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(items, "task") == {}


def test_land_at_task_meets_an_approved_merged_parent():
    items = [row("a1", "p1", "approved", merged=True), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(items, "task") == {"p2": ["b1"]}


@pytest.mark.parametrize("land_at", ["initiative", "ticket", "level"])
def test_at_initiative_a_parent_phase_is_met_only_once_it_is_merged_into_the_initiative_branch(land_at):
    """The merged flag is the landing record's: the phase is on the initiative branch, which a child is cut from."""
    built = [row("a1", "p1", "approved"), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(built, land_at) == {}
    merged = [row("a1", "p1", "approved", merged=True), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(merged, land_at) == {"p2": ["b1"]}
    landed = [row("a1", "p1", "done"), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(landed, land_at) == {"p2": ["b1"]}


def test_at_initiative_a_parent_phase_must_be_merged_whole():
    half = [row("a1", "p1", "approved", merged=True), row("a2", "p1", "approved"), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(half, "initiative") == {}


def test_at_initiative_a_need_inside_the_tasks_own_phase_is_met_by_an_approval():
    """Both tasks are on one phase branch, so the second builds on the first before the phase has merged anywhere."""
    items = [row("a1", "p1", "approved"), row("a2", "p1", "ready", ["a1"])]
    assert launchable_phases(items, "initiative") == {"p1": ["a2"]}



def test_quarantined_parent_task_blocks_the_child():
    items = [row("a1", "p1", "quarantined"), row("b1", "p2", "ready", ["a1"])]
    assert launchable_phases(items, "ticket") == {}


def test_done_need_adds_no_parent_edge():
    items = [row("a1", "p1", "done"), row("a2", "p1", "running"), row("b1", "p2", "ready", ["a1"])]
    assert _phase_parents(items) == {"p1": set(), "p2": set()}
    assert launchable_phases(items, "task") == {"p2": ["b1"]}


def test_arguments_are_not_mutated():
    items = [row("a1", "p1", "done"), row("b1", "p2", "ready", ["a1"])]
    before = [dict(item, needs=list(item["needs"])) for item in items]
    launchable_phases(items, "task")
    assert items == before


def test_a_need_held_as_text_still_holds_its_task_back_and_a_need_that_is_no_list_raises():
    rows = [{"id": "a", "phase": "p1", "state": "ready"}, {"id": "b", "phase": "p1", "state": "ready", "needs": "a"}]
    assert launchable_phases(rows, "task") == {"p1": ["a"]}  # "a" iterates to the one need a, which is not met
    with pytest.raises(TypeError):
        launchable_phases([{"id": "b", "phase": "p1", "state": "ready", "needs": 5}], "task")
