"""The patch_empty excerpt stops at every string the failure classifiers scan for; the runner holds a copy of them."""

from __future__ import annotations

from harness import cause_rule
from runner.claude_code_runner import _EXCERPT_CUT_MARKERS


def test_the_excerpt_cut_markers_cover_every_classifier_string() -> None:
    classifier = {
        *cause_rule._LIMIT_MARKERS,
        *cause_rule._AUTH_MARKERS,
        *cause_rule.TRANSIENT_AUTH,
        "patch_outside_scratch",
        cause_rule.PATCH_NOT_APPLIED,
        *cause_rule.CHECK_FAILED_SUBSTRINGS,
        # The classifier needs both words of this pair; cutting at the first one removes the pair.
        cause_rule.WORKTREE_PAIR[0],
    }
    assert set(_EXCERPT_CUT_MARKERS) == classifier
