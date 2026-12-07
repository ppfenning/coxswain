"""Pure cause type and deterministic attempt-cause rule. No I/O, clock, model or store."""

from __future__ import annotations

from typing import Literal, get_args

Cause = Literal["ticket", "code", "review", "harness", "unknown"]
CAUSES: tuple[str, ...] = get_args(Cause)

# Measured in harness/epic.py: kinds refused|no_work|unverified|infra|stale_base; reasons
# "patch did not apply: ...", "worktree <b> could not be created: ...",
# "the phase worktree could not be (re)created: ...".

# A node stopped by its budget, turn cap or the account's session limit did no work
# the ticket can be blamed for. Lowercase, matched against the lowercased reason. The
# last two are the banner text `LimitStop` carries (runner/claude_code_runner.py).
# `error_spend_cap` is the operator's --node-cap-usd stop: the runner renames the
# `error_max_budget_usd` subtype to it when the cap governs.
_LIMIT_MARKERS: tuple[str, ...] = (
    "error_max_budget_usd",
    "error_spend_cap",
    "error_max_turns",
    "reached maximum budget",
    "you've hit your session limit",
    "usage limit",
)

# An expired or missing credential means the node never ran. Lowercase, matched
# against the lowercased reason.
_AUTH_MARKERS: tuple[str, ...] = (
    "failed to authenticate",
    "oauth session expired",
    "not logged in",
    "invalid api key",
    "authentication_error",
)

# Not an auth stop: concurrent Claude Code processes collided on the OAuth refresh. The
# credential is fine and a retry works. Keep it out of `_AUTH_MARKERS`, which stop the
# whole run in harness/epic.py. Lowercase, matched against the lowercased reason.
TRANSIENT_AUTH: tuple[str, ...] = ("failed to refresh oauth token",)


# Must equal `harness.checks.HARNESS_FAULT_PREFIX`; this module imports nothing from the harness.
_HARNESS_FAULT_PREFIX = "harness fault:"

# Matched as a literal prefix only; the parse helper for these reasons is not used here.
_OUTSIDE_SURFACES_PREFIX = "configured check failed outside surfaces:"
_OUTSIDE_SURFACES_WHY = "tests outside surfaces"

# Must equal `harness.stale_base.WRONG_REPOSITORY_PREFIX`: a stale base whose missing files all live in another
# repository is the ticket's, not the base's.
_WRONG_REPOSITORY_PREFIX = "wrong repository:"

# Must equal `harness.stale_base.MISSING_TARGET_PREFIX`: a stale base whose ticket names a missing file or command is
# the ticket's, not the base's. A file the default branch has but the base lacks is not missing: it stays `harness`.
_MISSING_TARGET_PREFIX = "missing target:"


# Substrings of the reason that classify it, matched case-sensitively. The builder's patch_empty excerpt
# (runner/claude_code_runner.py) must never carry one: tests/test_excerpt_markers.py holds the two lists together.
PATCH_NOT_APPLIED = "patch did not apply"
WORKTREE_PAIR: tuple[str, str] = ("worktree", "could not be")
CHECK_FAILED_SUBSTRINGS: tuple[str, ...] = ("configured check failed", "configured checks failed")

# Must equal `harness.stale_base.EMPTY_BUILD_PREFIX`: an empty build whose own check fails carries that check's output,
# which may print any marker below; the check failing is the ticket's, whatever the output says.
_EMPTY_BUILD_PREFIX = "empty build:"


def is_auth_failure(reason: str) -> bool:
    """True when the reason carries an authentication marker; `classify_cause` asks the same."""
    return any(marker in reason.lower() for marker in _AUTH_MARKERS)


def classify_cause(kind: str, reason: str) -> Cause | None:
    """An empty build whose own check fails as ticket before any marker is read, then an authentication failure, then a budget, turn or session limit stop, then a transient OAuth refresh collision, then harness, an outside-surfaces check failure as ticket, code, a stale base whose files all live in another repository or whose ticket names a missing file or command as ticket, any other stale base, including a file the default branch has, as harness, ticket; None when no rule matches."""
    if reason.startswith(_EMPTY_BUILD_PREFIX):
        return "ticket"
    if is_auth_failure(reason):
        return "harness"
    if any(marker in reason.lower() for marker in _LIMIT_MARKERS):
        return "harness"
    if any(marker in reason.lower() for marker in TRANSIENT_AUTH):
        return "harness"
    if kind == "infra" or PATCH_NOT_APPLIED in reason:
        return "harness"
    if all(part in reason for part in WORKTREE_PAIR):
        return "harness"
    if reason.startswith(_HARNESS_FAULT_PREFIX):
        return "harness"
    if reason.startswith(_OUTSIDE_SURFACES_PREFIX):
        return "ticket"
    if any(text in reason for text in CHECK_FAILED_SUBSTRINGS):
        return "code"
    if kind == "stale_base" and reason.startswith((_WRONG_REPOSITORY_PREFIX, _MISSING_TARGET_PREFIX)):
        return "ticket"
    if kind == "stale_base":
        return "harness"
    if kind == "no_work":
        return "ticket"
    return None
