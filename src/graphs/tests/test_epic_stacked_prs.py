"""Stacked phase PRs: the base and hold rules on literal graphs, and one epic run against a recording gh binary."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from harness.epic_stacked import declared_graph, hold_reason, pr_body, pr_title, stacked_base, stacked_head
from tests.test_epic_driver import cart, drive, initiative, repo  # noqa: F401 -- cart and repo are fixtures

# p1 is the root, p2 needs p1, p3 needs p1 and p2: the graph, in declared order.
GRAPH = {"p1": [], "p2": ["p1"], "p3": ["p1", "p2"]}

GH_SHIM = f"""#!{sys.executable}
import json, os, sys
log = os.environ["GH_SHIM_LOG"]
args = sys.argv[1:]
seen = [json.loads(line) for line in open(log)] if os.path.exists(log) else []
if args[:2] == ["pr", "create"]:
    with open(log, "a") as out:
        out.write(json.dumps(args) + "\\n")
    print("https://forge.invalid/pr/" + str(sum(1 for a in seen if a[:2] == ["pr", "create"]) + 1))
elif args[:2] == ["pr", "view"]:
    heads = [a[a.index("--head") + 1] for a in seen if a[:2] == ["pr", "create"]]
    if args[2] in heads:
        print("https://forge.invalid/pr/existing")
    else:
        sys.stderr.write("no pull requests found for branch")
        sys.exit(1)
"""


@pytest.mark.parametrize(
    ("phase", "base"), [("p1", "main"), ("p2", "epic/demo/p1"), ("p3", "epic/demo/p1")]
)
def test_a_phase_is_based_on_the_default_branch_or_its_first_parent(phase: str, base: str) -> None:
    assert stacked_base(phase, GRAPH, "demo", "origin/main") == base


def test_a_phase_head_is_its_epic_branch() -> None:
    assert stacked_head("demo", "p2") == "epic/demo/p2"


def test_parents_are_listed_in_declared_phase_order() -> None:
    parents = {"p3": {"p2", "p1"}, "p2": {"p1"}, "p1": set()}
    assert declared_graph(["p1", "p2", "p3"], parents) == GRAPH


def test_a_phase_is_held_while_a_parent_has_no_pr() -> None:
    assert hold_reason("p1", GRAPH, set()) is None
    assert "'p1'" in (hold_reason("p2", GRAPH, set()) or "")
    assert "'p2'" in (hold_reason("p3", GRAPH, {"p1"}) or "")
    assert hold_reason("p3", GRAPH, {"p1", "p2"}) is None


def test_the_body_names_the_parents_the_base_does_not_carry() -> None:
    body = pr_body("demo", "p3", GRAPH, "epic/demo/p1")
    assert "epic/demo/p2" in body
    assert "epic/demo/p2" not in pr_body("demo", "p2", GRAPH, "epic/demo/p1")
    assert pr_title("demo", "p2") == "demo: phase p2"


@pytest.fixture
def gh_log(tmp_path, monkeypatch) -> Path:
    """A recording `gh` executable first on PATH; each call it records is one JSON line of arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "gh"
    shim.write_text(GH_SHIM, encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "gh.log"
    monkeypatch.setenv("GH_SHIM_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def creates(log: Path) -> list[list[str]]:
    return [a for a in map(json.loads, log.read_text().splitlines()) if a[:2] == ["pr", "create"]] if log.exists() else []


def flag(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def test_stacked_phases_open_draft_prs_in_dependency_order(repo, cart, tmp_path, gh_log) -> None:  # noqa: F811
    stacked = {**cart, "landing_areas": {**cart["landing_areas"], "phase_prs": "stacked"}}
    result, _ = drive(repo, stacked, tmp_path)
    made = creates(gh_log)
    assert [flag(a, "--head") for a in made] == ["epic/demo-initiative/p1-foundations", "epic/demo-initiative/p2-rollout"]
    assert [flag(a, "--base") for a in made] == ["main", "epic/demo-initiative/p1-foundations"]
    assert all("--draft" in a for a in made)
    by_phase = {p["phase"]: p for p in result["phases"]}
    assert [by_phase[p]["status"] for p in ("p1-foundations", "p2-rollout")] == ["complete", "complete"]
    assert by_phase["p2-rollout"]["phase_pr"]["draft"] is True
    assert not any("initiative_merge" in p for p in result["phases"])


def test_a_run_without_the_key_opens_no_pr_and_merges_into_the_initiative_branch(repo, cart, tmp_path, gh_log) -> None:  # noqa: F811
    result, _ = drive(repo, cart, tmp_path)
    assert creates(gh_log) == []
    assert [p["initiative_merge"]["status"] for p in result["phases"]] == ["merged", "merged"]
    assert not any("phase_pr" in p for p in result["phases"])
