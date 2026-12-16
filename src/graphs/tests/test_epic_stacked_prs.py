"""Stacked phase PRs: the base, body and hold rules on literal graphs, and a run without the key that is unchanged."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.epic_context import Ctx
from harness.epic_phase import uses_pr_branch
from harness.epic_stacked import (
    declared_graph,
    found_prs,
    hold_reason,
    pr_body,
    pr_record,
    recorded_prs,
    stacked_base,
    stacks_phase_prs,
)
from tests import test_epic_driver

repo, cart = test_epic_driver.repo, test_epic_driver.cart


def branch(phase: str) -> str:
    return f"epic/demo/{phase}"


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
    assert stacked_base(phase, GRAPH, branch, "origin/main") == base


def test_a_chain_stacks_each_phase_on_the_one_directly_below_it() -> None:
    bases = {p: stacked_base(p, CHAIN, branch, "origin/main") for p in CHAIN}
    assert bases == {"a": "main", "b": "epic/demo/a", "c": "epic/demo/b", "d": "epic/demo/c"}
    assert "Also needs" not in pr_body("demo", "d", CHAIN, bases["d"], branch)


def test_a_join_of_independent_roots_stacks_on_the_first_and_names_the_other() -> None:
    assert stacked_base("j", DIAMOND, branch, "origin/main") == "epic/demo/r1"
    assert "r2 (epic/demo/r2)" in pr_body("demo", "j", DIAMOND, "epic/demo/r1", branch)
    # k needs r2 and j; j carries r2, so k stacks on j and names no further parent.
    assert stacked_base("k", DIAMOND, branch, "origin/main") == "epic/demo/j"
    assert "Also needs" not in pr_body("demo", "k", DIAMOND, "epic/demo/j", branch)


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


def test_a_parent_whose_forge_lookup_is_unknown_has_no_pr_and_holds_the_child() -> None:
    lookups = {"p1": (True, "https://forge.invalid/pr/1"), "p2": (False, "gh: timed out"), "p3": (True, "")}
    assert found_prs(lookups) == {"p1"}
    assert "'p2'" in (hold_reason("p3", GRAPH, found_prs(lookups)) or "")


def test_a_found_pr_records_no_draft_state_and_an_opened_one_records_a_draft() -> None:
    found = pr_record("pr-1", "epic/demo/p1", "main", opened_here=False)
    assert found == {"url": "pr-1", "head": "epic/demo/p1", "base": "main"}
    assert pr_record("pr-1", "epic/demo/p1", "main", opened_here=True)["draft"] is True


def test_a_run_without_the_key_opens_no_pr_and_merges_into_the_initiative_branch(repo, cart, tmp_path) -> None:
    result, _ = test_epic_driver.drive(repo, cart, tmp_path)
    assert [p["initiative_merge"]["status"] for p in result["phases"]] == ["merged", "merged"]
    assert not any("phase_pr" in p for p in result["phases"])


def _ctx(tmp_path: Path, phase_prs: str, land_at: str) -> Ctx:
    return Ctx(repo=tmp_path, cartridge={"landing_areas": {"phase_prs": phase_prs}}, runner=None, specs={},
               run_id="r1", date="2026-12-10", max_parallel=1, ledger_path=tmp_path / "ledger",
               provider_profile="p", runs_dir=tmp_path / "runs", worktree_root=tmp_path / "wt", assume=None,
               fix_attempts=None, initiative_id="i", default_ref="main", environ={}, land_at=land_at)


@pytest.mark.parametrize(
    ("phase_prs", "land_at", "stacks"),
    [("stacked", "initiative", True), ("merge", "initiative", False), ("stacked", "task", False)],
)
def test_phases_stack_only_on_initiative_landing_with_the_stacked_key(
    tmp_path: Path, phase_prs: str, land_at: str, stacks: bool
) -> None:
    assert stacks_phase_prs(_ctx(tmp_path, phase_prs, land_at)) is stacks


@pytest.mark.parametrize(
    ("initiative", "needs_pr", "initiative_branch", "stacked", "uses"),
    [
        (True, True, False, False, True),
        (True, False, True, False, True),
        (True, False, False, False, False),
        (False, True, True, False, False),
        (True, True, True, True, False),
    ],
)
def test_a_stacked_phase_is_never_cut_from_a_leftover_pr_branch(
    initiative: bool, needs_pr: bool, initiative_branch: bool, stacked: bool, uses: bool
) -> None:
    assert uses_pr_branch(initiative, needs_pr, initiative_branch, stacked) is uses
