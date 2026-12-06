"""The patch_empty excerpt stops at every string the failure classifiers scan for; the runner holds a copy of them."""

from __future__ import annotations

import pytest

from harness import cause_rule
from runner.claude_code_runner import _EXCERPT_CUT_MARKERS, builder_reason_excerpt

PREFIX = "node 'build' patch_empty: the scratch tree has no changes to show for it"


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


@pytest.mark.parametrize(
    "phrase",
    [
        "the worktree could not be updated",
        "The Worktree COULD NOT BE reset",
        "the patch did not apply",
        "the configured check failed",
        "the configured checks failed",
        "you've hit your session limit",
        "Failed to authenticate",
        "failed to refresh oauth token",
    ],
)
def test_a_builder_message_carrying_a_classifier_string_still_classifies_as_ticket(phrase: str) -> None:
    reason = f"{PREFIX}: {builder_reason_excerpt(f'The frobnicate API is missing. {phrase}')}"
    assert "frobnicate API is missing" in reason
    assert cause_rule.classify_cause("no_work", reason) == "ticket"
