"""The follow-up a phase's cap approval files for the fat it approved over, as a pure mapping."""

from __future__ import annotations

import pytest

from harness.epic_fat_followup import fat_follow_up
from harness.initiative_review import QUEUE_PHASE

FINDINGS = [
    {"kind": "fat", "charter_principle": "A8", "detail": "the docstring narrates the code", "file": "src/a.py"},
    {"kind": "style", "claim": "name shadows a builtin", "detail": "rename `id`", "file": ""},
]


def test_a_deferred_list_gives_a_follow_up_naming_the_phase_and_each_finding() -> None:
    got = fat_follow_up("cap-file", "demo-initiative", "/srv/demo", FINDINGS)

    assert got is not None
    assert set(got) == {"title", "repo", "lint", "body"}
    assert got["title"] == "Cleanup after phase cap-file of demo-initiative"
    assert got["repo"] == "/srv/demo"
    assert "\n" not in got["lint"] and got["lint"].endswith(".")
    assert "Phase cap-file of initiative demo-initiative was approved at the round cap" in got["body"]
    assert "- fat in src/a.py: A8: the docstring narrates the code" in got["body"]
    assert "- style: name shadows a builtin: rename `id`" in got["body"]


def test_two_initiatives_with_one_phase_name_get_two_titles() -> None:
    first = fat_follow_up("cap-file", "demo-one", "/srv/demo", FINDINGS)
    second = fat_follow_up("cap-file", "demo-two", "/srv/demo", FINDINGS)

    assert first is not None and second is not None
    assert first["title"] != second["title"]


def test_the_initiative_review_s_follow_up_names_the_initiative_not_the_reserved_phase() -> None:
    got = fat_follow_up(QUEUE_PHASE, "demo-initiative", "/srv/demo", FINDINGS)

    assert got is not None
    assert got["title"] == "Cleanup after initiative review of demo-initiative"
    assert "Initiative demo-initiative was approved at the round cap" in got["body"]
    assert f"phase {QUEUE_PHASE}" not in got["title"] + got["lint"] + got["body"]


@pytest.mark.parametrize("deferred", [[], None, "fat", [None, 3]], ids=["empty", "none", "text", "not-findings"])
def test_an_empty_or_absent_list_gives_no_follow_up(deferred: object) -> None:
    assert fat_follow_up("cap-file", "demo-initiative", "/srv/demo", deferred) is None
