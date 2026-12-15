"""File the fat a phase review approved over at the revision cap as a follow-up intake that waits on the initiative.

`review_loop.recorded` approves a cap round whose findings are all fat or style, with a reason that starts with
`FAT_LEFT`. The lane then hands those findings (`review_fat.deferred_fat`) to the edge here. The pure core makes the
follow-up mapping `agent_tools.follow_up_intake.file_follow_up` reads. The harness never imports the tools package, so
the function arrives on `Ctx.file_follow_up`, passed in by the composition root as `DecomposePorts.file_follow_up` is.

The intake names the repository the initiative's phase row recorded, as recorded (the tilde form), never the lane's
own clone under the worktree root, which is removed once the initiative lands.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from harness.epic_context import Ctx
from harness.epic_types import as_list, as_mapping
from harness.initiative_review import QUEUE_PHASE, cleanup_title


def _finding_line(finding: Mapping[str, object]) -> str:
    """One bullet: the finding's kind and file, then the principle or claim and its detail."""
    kind = str(finding.get("kind") or "fat")
    file = str(finding.get("file") or "")
    what = str(finding.get("charter_principle") or finding.get("claim") or "")
    text = ": ".join(part for part in (what, str(finding.get("detail") or "")) if part)
    return f"- {kind}" + (f" in {file}" if file else "") + (f": {text}" if text else "")


def fat_follow_up(phase: str, initiative_id: str, repo: str, deferred_fat: object) -> dict[str, str] | None:
    """The follow-up for the findings a cap round deferred, or None when the list is empty or absent."""
    findings = [found for found in map(as_mapping, as_list(deferred_fat)) if found]
    if not findings:
        return None
    lines = "\n".join(_finding_line(found) for found in findings)
    review = phase == QUEUE_PHASE
    what = "the review of the whole initiative" if review else f"the review of phase {phase}"
    done = f"Initiative {initiative_id}" if review else f"Phase {phase} of initiative {initiative_id}"
    return {
        "title": cleanup_title(phase, initiative_id),
        "repo": repo,
        "lint": f"Fix the fat and style findings {what} left standing at the revision cap.",
        "body": f"{done} was approved at the round cap on these findings alone:\n\n{lines}\n",
    }


def file_phase_fat_follow_up(ctx: Ctx, phase: str, deferred_fat: object, repo: str) -> str | None:
    """Edge. File a cap approval's `deferred_fat` as an intake waiting on the initiative; its relative path, or None.

    `repo` is the repository the initiative recorded, passed on as given; the context's checkout is never filed.
    None after one printed line when the initiative recorded no repo, the filing failed or the run was given no
    filing function. The phase's approval is never read or changed here."""
    follow_up = fat_follow_up(phase, ctx.initiative_id, repo, deferred_fat)
    if follow_up is None:
        return None
    if not repo:
        print(f"fat follow-up: {follow_up['title']!r} not filed: the initiative recorded no repo")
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
