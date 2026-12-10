"""Stacked phase PRs: the base, body and hold rules on literal graphs, and a run without the key that is unchanged."""

from __future__ import annotations

import pytest

from harness.epic_stacked import declared_graph, hold_reason, pr_body, recorded_prs, stacked_base
from tests import test_epic_driver

repo, cart = test_epic_driver.repo, test_epic_driver.cart

# p1 is the root, p2 needs p1, p3 needs p1 and p2: the graph, in declared order.
GRAPH = {"p1": [], "p2": ["p1"], "p3": ["p1", "p2"]}
# A chain of three: each phase needs the one before it, and p3 names both below it.
CHAIN = {"a": [], "b": ["a"], "c": ["a", "b"], "d": ["a", "b", "c"]}
# A diamond: two independent roots join in p3, then p4 needs the join and one root.
DIAMOND = {"r1": [], "r2": [], "j": ["r1", "r2"], "k": ["r2", "j"]}


@pytest.mark.parametrize(
    ("phase", "base"), [("p1", "main"), ("p2", "epic/demo/p1"), ("p3", "epic/demo/p2")]
)
def test_a_phase_is_based_on_the_default_branch_or_the_parent_that_carries_the_others(phase: str, base: str) -> None:
    assert stacked_base(phase, GRAPH, "demo", "origin/main") == base


def test_a_chain_stacks_each_phase_on_the_one_directly_below_it() -> None:
    bases = {p: stacked_base(p, CHAIN, "demo", "origin/main") for p in CHAIN}
    assert bases == {"a": "main", "b": "epic/demo/a", "c": "epic/demo/b", "d": "epic/demo/c"}
    assert "Also needs" not in pr_body("demo", "d", CHAIN, bases["d"])


def test_a_join_of_independent_roots_stacks_on_the_first_and_names_the_other() -> None:
    assert stacked_base("j", DIAMOND, "demo", "origin/main") == "epic/demo/r1"
    assert "r2 (epic/demo/r2)" in pr_body("demo", "j", DIAMOND, "epic/demo/r1")
    # k needs r2 and j; j carries r2, so k stacks on j and names no further parent.
    assert stacked_base("k", DIAMOND, "demo", "origin/main") == "epic/demo/j"
    assert "Also needs" not in pr_body("demo", "k", DIAMOND, "epic/demo/j")


def test_parents_are_listed_in_declared_phase_order() -> None:
    parents = {"p3": {"p2", "p1"}, "p2": {"p1"}, "p1": set()}
    assert declared_graph(["p1", "p2", "p3"], parents) == GRAPH


def test_a_phase_is_held_while_a_parent_has_no_pr() -> None:
    assert hold_reason("p1", GRAPH, set()) is None
    assert "'p1'" in (hold_reason("p2", GRAPH, set()) or "")
    assert "'p2'" in (hold_reason("p3", GRAPH, {"p1"}) or "")
    assert hold_reason("p3", GRAPH, {"p1", "p2"}) is None


def test_a_child_whose_parent_pr_is_already_recorded_is_not_held() -> None:
    records = [
        {"phase": "p1", "status": "complete", "phase_pr": {"url": "pr-1", "head": "epic/demo/p1", "base": "main"}},
        {"phase": "p2", "status": "awaiting_land", "reason": "its PR was not opened"},
    ]
    assert recorded_prs(records) == {"p1"}
    assert hold_reason("p2", GRAPH, recorded_prs(records)) is None
    assert "'p2'" in (hold_reason("p3", GRAPH, recorded_prs(records)) or "")


def test_a_run_without_the_key_opens_no_pr_and_merges_into_the_initiative_branch(repo, cart, tmp_path) -> None:
    result, _ = test_epic_driver.drive(repo, cart, tmp_path)
    assert [p["initiative_merge"]["status"] for p in result["phases"]] == ["merged", "merged"]
    assert not any("phase_pr" in p for p in result["phases"])
