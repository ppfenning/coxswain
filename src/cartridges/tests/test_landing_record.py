"""The landing record's state tables: phase, wave and initiative states derived from the record and the task rows."""
from __future__ import annotations

import pytest

from core import landing_record as lr
from core.jsontypes import ShapeError

NOW = "2026-11-12T10:00:00Z"
LATER = "2026-11-12T10:05:00Z"


def task(ident: str, phase: str, state: str = "ready", needs: tuple[str, ...] = ()) -> dict:
    return {"id": ident, "phase": phase, "state": state, "needs": list(needs)}


def record(**phases: dict) -> dict:
    base = lr.new_record("i", repo="~/repos/x", branch="init/i", parent="main", base_sha="b" * 40, now=NOW)
    return {**base, "phases": phases}


# Two waves: p1 and p2 have no parent; p3 needs both; p10 needs p3.
TWO_WAVES = [
    task("a", "p1"), task("b", "p2"), task("c", "p3", needs=("a", "b")), task("d", "p10", needs=("c",)),
]


def test_phase_parents_come_from_task_needs_across_phases() -> None:
    assert lr.phase_parents(TWO_WAVES) == {"p1": set(), "p2": set(), "p3": {"p1", "p2"}, "p10": {"p3"}}


def test_waves_are_depths_and_merge_order_is_parents_first_in_natural_order() -> None:
    parents = lr.phase_parents(TWO_WAVES)
    assert lr.waves(parents) == [["p1", "p2"], ["p3"], ["p10"]]
    assert lr.merge_order(parents) == ["p1", "p2", "p3", "p10"]
    assert lr.dependents(parents, "p1") == {"p3", "p10"}


def test_the_integrate_phase_needs_no_other_phase_so_a_conflict_filed_at_run_start_merges_first() -> None:
    tasks = [task("a", "p1"), task("b", "p2"), task("fix", lr.INTEGRATE_PHASE)]
    assert lr.phase_parents(tasks)[lr.INTEGRATE_PHASE] == set()
    assert lr.placeable_phases(record(), tasks) == ["integrate", "p1", "p2"]


def test_phases_on_a_cycle_wait_instead_of_recursing_forever() -> None:
    # p1 needs p2 and p2 needs p1, so neither can merge first. Before this, phase_state recursed until RecursionError,
    # which ended the chair's whole fact gathering (seen restoring a store slice for H6).
    tasks = [task("a", "p1", needs=("b",)), task("b", "p2", needs=("a",)), task("c", "p3")]
    assert lr.phase_states(record(), tasks) == {"p1": "waiting", "p2": "waiting", "p3": "open"}


def test_phase_cycle_names_one_cycle_as_a_path_and_none_for_a_dag() -> None:
    assert lr.phase_cycle({"p1": {"p2"}, "p2": {"p1"}, "p3": set()}) == ["p1", "p2", "p1"]
    assert lr.phase_cycle({"p1": set(), "p2": {"p3"}, "p3": {"p10"}, "p10": {"p2"}}) == ["p2", "p3", "p10", "p2"]
    assert lr.phase_cycle(lr.phase_parents(TWO_WAVES)) == []
    assert lr.phase_cycle({"p1": {"p1"}}) == []  # a phase's own needs are not a cycle
    assert lr.phase_cycle({}) == []


def test_a_new_initiative_has_wave_one_open_and_the_rest_waiting() -> None:
    assert lr.phase_states(record(), TWO_WAVES) == {"p1": "open", "p2": "open", "p3": "waiting", "p10": "waiting"}
    assert lr.placeable_phases(record(), TWO_WAVES) == ["p1", "p2"]
    assert lr.mergeable_phases(record(), TWO_WAVES) == []
    assert lr.initiative_state(record(), TWO_WAVES) == "building"


def test_a_phase_with_every_task_approved_is_built_and_only_a_merge_opens_its_children() -> None:
    tasks = [task("a", "p1", "approved"), task("b", "p2", "approved"), *TWO_WAVES[2:]]
    assert lr.phase_states(record(), tasks) == {"p1": "built", "p2": "built", "p3": "waiting", "p10": "waiting"}
    assert lr.mergeable_phases(record(), tasks) == ["p1", "p2"]
    one = record(p1={"state": "merged", "tip": "1" * 40, "merge_sha": "2" * 40})
    assert lr.phase_states(one, tasks)["p3"] == "waiting", "p2 is built but not merged"
    both = record(p1={"state": "merged"}, p2={"state": "merged"})
    assert lr.phase_states(both, tasks) == {"p1": "merged", "p2": "merged", "p3": "open", "p10": "waiting"}
    assert lr.placeable_phases(both, tasks) == ["p3"]


def test_a_queued_phase_reads_queued_until_it_merges() -> None:
    tasks = [task("a", "p1", "approved")]
    assert lr.phase_states(record(p1={"state": "queued"}), tasks) == {"p1": "queued"}
    assert lr.mergeable_phases(record(p1={"state": "queued"}), tasks) == ["p1"]


def test_a_phase_whose_tasks_are_all_done_reads_merged_whatever_the_record_says() -> None:
    tasks = [task("a", "p1", "done"), task("x", "p1", "dropped"), task("c", "p3", needs=("a",))]
    assert lr.phase_states(None, tasks) == {"p1": "merged", "p3": "open"}


def test_a_merged_phase_that_gains_work_reads_by_its_tasks_again_until_it_merges_once_more() -> None:
    carried = record(p1={"state": "merged", "tasks": ["a"]})
    assert lr.phase_state(carried, "p1", [task("a", "p1", "approved")]) == "merged"
    assert lr.phase_state(carried, "p1", [task("a", "p1", "approved"), task("fix", "p1")]) == "open"
    assert lr.phase_state(carried, "p1", [task("a", "p1", "approved"), task("fix", "p1", "approved")]) == "built"
    assert lr.phase_state(carried, "p1", [task("a", "p1", "approved"), task("gone", "p1", "dropped")]) == "merged"
    sent_back = [task("a", "p1", "ready"), task("c", "p2", needs=("a",))]
    assert lr.phase_states(carried, sent_back) == {"p1": "open", "p2": "waiting"}, "its children wait again"
    assert lr.merged_tasks(carried, [task("a", "p1", "approved"), task("fix", "p1", "approved")]) == []
    # An entry with no list of carried tasks (written by hand, or before merges recorded one) is trusted.
    assert lr.phase_state(record(p1={"state": "merged"}), "p1", [task("a", "p1", "approved")]) == "merged"
    assert lr.phase_state(record(p1={"state": "merged"}), "p1", [task("a", "p1")]) == "open"


def test_waves_go_green_when_every_phase_of_the_wave_is_merged() -> None:
    tasks = [task("a", "p1", "approved"), task("b", "p2", "approved"), *TWO_WAVES[2:]]
    rec = {**record(p1={"state": "merged"}, p2={"state": "merged"}), "waves": {"1": {"green_tip": "9" * 40}}}
    assert lr.wave_states(rec, tasks) == [
        {"wave": 1, "phases": ["p1", "p2"], "state": "green", "green_tip": "9" * 40},
        {"wave": 2, "phases": ["p3"], "state": "open", "green_tip": None},
        {"wave": 3, "phases": ["p10"], "state": "open", "green_tip": None},
    ]


def test_blocked_stands_while_a_task_is_quarantined_and_conflicted_while_a_rectify_task_is_open() -> None:
    quarantined = [task("a", "p1", "quarantined")]
    assert lr.phase_states(record(p1={"state": "blocked"}), quarantined) == {"p1": "blocked"}
    assert lr.initiative_state(record(p1={"state": "blocked"}), quarantined) == "blocked"
    released = [task("a", "p1", "ready")]
    assert lr.phase_states(record(p1={"state": "blocked"}), released) == {"p1": "open"}
    rectifying = [task("a", "p1", "approved"), task("a-rectify", "p1", "ready")]
    assert lr.phase_states(record(p1={"state": "conflicted"}), rectifying) == {"p1": "conflicted"}
    assert lr.placeable_phases(record(p1={"state": "conflicted"}), rectifying) == ["p1"], "the rectify task builds there"
    assert lr.initiative_state(record(p1={"state": "conflicted"}), rectifying) == "conflicted"
    rectified = [task("a", "p1", "approved"), task("a-rectify", "p1", "approved")]
    assert lr.phase_states(record(p1={"state": "conflicted"}), rectified) == {"p1": "built"}


def test_the_initiative_is_assembled_when_every_phase_is_merged_then_pr_open_then_landed() -> None:
    tasks = [task("a", "p1", "approved"), task("b", "p2", "approved")]
    merged = record(p1={"state": "merged"}, p2={"state": "merged"})
    assert lr.initiative_state(merged, tasks) == "assembled"
    assert lr.initiative_state({**merged, "state": "pr_open"}, tasks) == "pr_open"
    assert lr.initiative_state({**merged, "state": "landed"}, tasks) == "landed"
    assert lr.initiative_state(None, [task("a", "p1", "done"), task("b", "p2", "dropped")]) == "landed"
    assert lr.initiative_state(None, []) == "draft"


def test_merged_tasks_are_the_approved_tasks_of_merged_phases_only() -> None:
    tasks = [task("a", "p1", "approved"), task("b", "p2", "approved"), task("c", "p3", "ready", needs=("a",))]
    assert lr.merged_tasks(record(p1={"state": "merged"}), tasks) == ["a"]
    assert lr.merged_tasks(record(), tasks) == []


def test_phase_moves_follow_the_table_and_merged_is_final() -> None:
    rec = lr.with_phase(record(), "p1", NOW, state="queued")
    rec = lr.with_phase(rec, "p1", LATER, state="merged", tip="1" * 40, merge_sha="2" * 40)
    assert rec["phases"]["p1"] == {"state": "merged", "tip": "1" * 40, "merge_sha": "2" * 40, "updated_at": LATER}
    assert rec["updated_at"] == LATER
    with pytest.raises(lr.RecordError, match="p1 cannot move from merged to open"):
        lr.with_phase(rec, "p1", LATER, state="open")
    assert lr.with_phase(rec, "p1", LATER, note="kept")["phases"]["p1"]["state"] == "merged"


def test_initiative_moves_follow_the_table() -> None:
    rec = lr.with_state(record(), "assembled", LATER)
    rec = lr.with_state(rec, "pr_open", LATER, pr={"number": 7, "url": "https://forge.example/pull/7"})
    assert (rec["state"], rec["pr"]["number"]) == ("pr_open", 7)
    rec = lr.with_state(rec, "landed", LATER)
    with pytest.raises(lr.RecordError, match="cannot move from landed to building"):
        lr.with_state(rec, "building", LATER)
    with pytest.raises(lr.RecordError, match="cannot move from building to pr_open"):
        lr.with_state(record(), "pr_open", LATER)


def test_recorded_shas_are_the_base_and_every_merged_phase_tip_and_merge() -> None:
    rec = record(
        p1={"state": "merged", "tip": "1" * 40, "merge_sha": "2" * 40},
        p2={"state": "queued", "tip": "3" * 40},
        p10={"state": "merged", "tip": "4" * 40, "merge_sha": "5" * 40},
    )
    assert lr.recorded_shas(rec) == ["b" * 40, "1" * 40, "2" * 40, "4" * 40, "5" * 40]


def test_split_moves_the_blocked_phase_and_its_dependents_and_refuses_when_a_merged_phase_depends_on_it() -> None:
    parents = lr.phase_parents(TWO_WAVES)
    states = {"p1": "merged", "p2": "merged", "p3": "blocked", "p10": "waiting"}
    assert lr.blocked_split(parents, states, "p3") == (["p3", "p10"], None)
    assert lr.blocked_split(parents, {**states, "p10": "merged"}, "p3") == ([], "merged phase(s) p10 depend on blocked phase p3")


def test_split_never_moves_the_integrate_phase() -> None:
    parents = lr.phase_parents([task("a", "p1"), task("fix", lr.INTEGRATE_PHASE)])
    assert lr.blocked_split(parents, {"p1": "open", "integrate": "blocked"}, lr.INTEGRATE_PHASE) == (
        [], "the integrate phase resolves this initiative's branch with its parent and cannot move to another",
    )


def _layer(initiative: str, branch: str, parent: str, state: str = "building") -> dict:
    return {"initiative": initiative, "branch": branch, "parent": parent, "state": state}


def test_a_stacked_record_takes_forward_the_parent_of_each_landed_layer_below_it() -> None:
    a = _layer("a", "init/a", "main")
    b = _layer("b", "init/b", "init/a")
    c = _layer("c", "init/c", "init/b")
    def resolved(record, records):
        parent, unknown = lr.stack_resolved_parent(record, lr.Listing(tuple(records)), stacked=True, epic_branch="main")
        assert unknown is None
        return parent

    assert resolved(c, [a, b, c]) == "init/b", "the layer below has not landed: its branch is the parent"
    assert resolved(c, [a, {**b, "state": "landed"}, c]) == "init/a"
    assert resolved(c, [{**a, "state": "landed"}, {**b, "state": "landed"}, c]) == "main"
    assert resolved(a, [a, b, c]) == "main"
    loop = [_layer("x", "init/x", "init/y", "landed"), _layer("y", "init/y", "init/x", "landed")]
    assert resolved(_layer("z", "init/z", "init/x"), loop) in ("init/x", "init/y"), "a cycle ends"


def test_follow_up_ids_take_the_first_free_number() -> None:
    assert lr.follow_up_id("aim-slack", {"aim-slack"}) == "aim-slack-2"
    assert lr.follow_up_id("aim-slack", {"aim-slack", "aim-slack-2"}) == "aim-slack-3"
    assert lr.follow_up_id("aim-slack-2", {"aim-slack", "aim-slack-2"}) == "aim-slack-3"


def test_a_stored_record_reads_back_as_itself():
    stored = {**record(p1={"state": "merged", "tasks": ["t1"], "merge_sha": "m" * 40}), "pr": None, "future_key": 1,
              "held": {"reason": "origin's branch lacks p1", "since": NOW}}
    assert lr.record_from_store(stored) is stored


@pytest.mark.parametrize(("stored", "named"), [
    ([], "expected an object"),
    ({"initiative": "i", "phases": {"p1": {"tasks": "t1"}}}, r"landing record\.phases\.p1\.tasks: expected a list"),
    ({"initiative": "i", "pr": {"url": 5}}, r"landing record\.pr"),
    ({"initiative": "i", "adopted": "yes"}, r"landing record\.adopted: expected bool"),
    ({"initiative": "i", "held": "the branch moved"}, r"landing record\.held"),
    ({"initiative": "i", "held": {"reason": 3}}, r"landing record\.held"),
])
def test_a_malformed_stored_record_is_refused_naming_the_bad_key(stored, named):
    with pytest.raises(ShapeError, match=named):
        lr.record_from_store(stored)


def conflicted(**phases: dict) -> dict:
    return {**record(**phases), "state": "conflicted"}


DONE_P1 = [task("a", "p1", "done")]


@pytest.mark.parametrize("status", ["merged", "up_to_date"])
def test_a_conflicted_record_resolves_when_its_other_phases_are_merged_and_the_trial_is_clean(status) -> None:
    tasks = [*DONE_P1, task("i", "integrate", "ready")]
    assert lr.resolved_conflict(conflicted(), status, tasks) is True


@pytest.mark.parametrize("status", ["conflict", "error", "busy"])
def test_a_conflicted_record_stays_while_the_trial_merge_does_not_come_clean(status) -> None:
    assert lr.resolved_conflict(conflicted(), status, DONE_P1) is False


def test_a_conflicted_record_stays_while_a_phase_other_than_integrate_is_unmerged() -> None:
    tasks = [task("a", "p1", "done"), task("b", "p2", "ready")]
    assert lr.resolved_conflict(conflicted(), "merged", tasks) is False


def test_a_record_that_is_not_conflicted_does_not_resolve() -> None:
    assert lr.resolved_conflict(record(), "merged", DONE_P1) is False


def test_an_assembled_move_sets_a_stored_integrate_entry_merged_and_leaves_the_other_phases() -> None:
    before = conflicted(integrate={"state": "conflicted"}, p1={"state": "merged"})
    after = lr.assembled_after_conflict(before, LATER)
    assert (after["state"], after["phases"]["integrate"]["state"], after["phases"]["p1"]) == ("assembled", "merged", {"state": "merged"})
    assert before["state"] == "conflicted"


def test_an_assembled_move_adds_no_integrate_entry_the_record_never_had() -> None:
    assert "integrate" not in lr.assembled_after_conflict(conflicted(p1={"state": "merged"}), LATER)["phases"]
