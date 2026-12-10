"""Classify `gh run list` output. Pure: no gh call, clock or environment."""

from dataclasses import dataclass
from typing import Any, Literal

Kind = Literal["startup_failure", "no_workflow", "unknown"]

_GREEN_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})


@dataclass(frozen=True)
class Verdict:
    kind: Kind
    name: str = ""
    url: str = ""


def filter_runs(runs: list[dict[str, Any]], head_sha: str | None = None) -> list[dict[str, Any]]:
    """Keep only runs matching `head_sha` when a head SHA is given."""
    return [r for r in runs if r.get("headSha") == head_sha] if head_sha else runs


def classify_runs(runs: list[dict[str, Any]], head_sha: str | None = None) -> Verdict:
    """The first startup_failure run in list order wins, wherever it sits; a missing conclusion is not one."""
    scoped = filter_runs(runs, head_sha)
    failed = next((r for r in scoped if r.get("conclusion") == "startup_failure"), None)
    if failed is not None:
        return Verdict("startup_failure", failed["name"], failed["url"])
    if not scoped:
        return Verdict("no_workflow")
    return Verdict("unknown")


def pr_runs_state(runs: list[dict[str, Any]], branch: str, head_sha: str | None = None) -> tuple[str, str]:
    """`(state, detail)` for `pull_request` workflow runs on `head_sha` (`missing`, `startup_failure`, `pending`, `failed`, `green`)."""
    scoped = filter_runs(runs, head_sha)
    if not scoped:
        return "missing", ""
    startup = next((r for r in scoped if r.get("conclusion") == "startup_failure"), None)
    if startup is not None:
        return "startup_failure", render_verdict(Verdict("startup_failure", startup.get("name", ""), startup.get("url", "")), branch)
    if any(r.get("status") != "completed" for r in scoped):
        return "pending", ""
    failed = next((r for r in scoped if r.get("conclusion") not in _GREEN_CONCLUSIONS), None)
    if failed is not None:
        return "failed", f"workflow {failed.get('name', '')} concluded {failed.get('conclusion')}: {failed.get('url', '')}"
    return "green", ""


def render_verdict(verdict: Verdict, branch: str) -> str:
    """One message line; the branch is a parameter because the verdict does not carry it."""
    if verdict.kind == "startup_failure":
        return f"workflow {verdict.name} hit startup_failure: {verdict.url}"
    if verdict.kind == "no_workflow":
        return f"no workflow ran for branch {branch}"
    return f"no startup_failure among the runs for branch {branch}"
