"""File the fat a cap round approved over as a follow-up intake that waits on the current initiative.

A task the review approved at the revision cap, on fat or style findings alone, carries them as
`fix_loop.deferred_fat`. The pure core makes the follow-up mapping `agent_tools.follow_up_intake.file_follow_up`
reads; the edge hands it to that function. The harness never imports the tools package, so the function arrives
on `Ctx.file_follow_up`, passed in by the composition root as `DecomposePorts.file_follow_up` is.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from harness.epic_context import Ctx
from harness.epic_types import as_list, as_mapping


def _finding_line(finding: Mapping[str, object]) -> str:
    """One bullet: the finding's kind and file, then the principle or claim and its detail."""
    kind = str(finding.get("kind") or "fat")
    file = str(finding.get("file") or "")
    what = str(finding.get("charter_principle") or finding.get("claim") or "")
    text = ": ".join(part for part in (what, str(finding.get("detail") or "")) if part)
    return f"- {kind}" + (f" in {file}" if file else "") + (f": {text}" if text else "")


def fat_follow_up(
    task_id: str, title: str, initiative_id: str, repo: str, deferred_fat: object
) -> dict[str, str] | None:
    """The follow-up for the findings a cap round deferred, or None when the list is empty or absent."""
    findings = [found for found in map(as_mapping, as_list(deferred_fat)) if found]
    if not findings:
        return None
    lines = "\n".join(_finding_line(found) for found in findings)
    return {
        "title": f"Cleanup after {task_id}: {title}",
        "repo": repo,
        "lint": f"Fix the fat and style findings the review of {task_id} left standing at the revision cap.",
        "body": (
            f"Task {task_id} ({title}) of initiative {initiative_id} was approved at the round cap on these "
            f"findings alone:\n\n{lines}\n"
        ),
    }


def fat_follow_up_of(
    result: Mapping[str, object], item: Mapping[str, object], initiative_id: str
) -> dict[str, str] | None:
    """`fat_follow_up` for a task's lifecycle `result`, with the task's id, title and repo read from its work `item`."""
    task_id = str(item.get("id") or result.get("ticket") or "")
    return fat_follow_up(
        task_id,
        str(item.get("title") or task_id),
        initiative_id,
        str(item.get("repo") or ""),
        as_mapping(result.get("fix_loop")).get("deferred_fat"),
    )


def file_fat_follow_up(ctx: Ctx, result: Mapping[str, object], item: Mapping[str, object]) -> str | None:
    """Edge. File `result`'s deferred fat as an intake waiting on the initiative; its relative path, or None.

    None after one printed line when the filing failed or the run was given no filing function, and None with
    no line when nothing was deferred. The task's approval is never read or changed here."""
    follow_up = fat_follow_up_of(result, item, ctx.initiative_id)
    if follow_up is None:
        return None
    if ctx.file_follow_up is None:
        print(f"fat follow-up: {follow_up['title']!r} was not filed: this run has no filing function")
        return None
    # The shared runner is the run's own; a phase's runner view points at its worktree, not the workspace.
    runner = ctx.shared_runner if ctx.shared_runner is not None else ctx.runner
    workspace = Path(getattr(runner, "cwd", None) or Path.cwd())
    try:
        filed: str | None = ctx.file_follow_up(
            ctx.runs_dir, workspace, follow_up, after=ctx.initiative_id, date=ctx.date, home=str(Path.home())
        )
    except (OSError, ValueError) as exc:
        print(f"fat follow-up: {follow_up['title']!r} was not filed: {exc}")
        return None
    if filed is None:
        print(f"fat follow-up: {follow_up['title']!r} was not filed")
    return filed
