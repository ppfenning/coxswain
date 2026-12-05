"""The patch_empty excerpt stops at the strings the failure classifiers scan for; the runner holds a copy of them."""

from __future__ import annotations

from harness import cause_rule
from harness.stale_base import is_patch_empty
from runner.claude_code_runner import _EXCERPT_CUT_MARKERS


def test_the_excerpt_cut_markers_are_the_classifier_markers() -> None:
    classifier = (
        *cause_rule._LIMIT_MARKERS,
        *cause_rule._AUTH_MARKERS,
        *cause_rule.TRANSIENT_AUTH,
        "patch_outside_scratch",
    )
    assert sorted(_EXCERPT_CUT_MARKERS) == sorted(classifier)


def test_a_patch_empty_failure_is_told_from_a_patch_outside_scratch_one() -> None:
    assert is_patch_empty("patch_empty: the API is not there")
    assert not is_patch_empty("patch_empty patch_outside_scratch")
