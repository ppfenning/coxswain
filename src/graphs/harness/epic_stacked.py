"""Stacked phase PRs: every phase of an epic gets its own draft PR, based on the phase below it.

The core is pure and takes a phase graph: a mapping of phase to its parent phases, in declared phase order. The one
edge, `open_stacked_pr`, publishes the phase branch and opens, or finds, its PR."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from harness.epic_branches import existing_pr, open_review_pr
from harness.epic_context import Ctx
from harness.epic_phase_branch import publish_branch


def declared_graph(order: Sequence[str], parents: Mapping[str, Collection[str]]) -> dict[str, list[str]]:
    """Each phase's parents, sorted into the declared phase `order`; a parent the order omits follows, by name."""
    rank = {p: i for i, p in enumerate(order)}
    return {
        phase: sorted(ps, key=lambda p: (rank.get(p, len(rank)), p)) for phase, ps in parents.items()
    }


def stacked_head(initiative: str, phase: str) -> str:
    return f"epic/{initiative}/{phase}"


def stacked_base(phase: str, graph: Mapping[str, Sequence[str]], initiative: str, default_ref: str) -> str:
    """The default branch for a root phase, else the branch of the first parent in declared order."""
    parents = graph.get(phase) or []
    return stacked_head(initiative, parents[0]) if parents else default_ref.removeprefix("origin/")


def hold_reason(phase: str, graph: Mapping[str, Sequence[str]], opened: Collection[str]) -> str | None:
    """Why `phase` may not open its PR yet: the first parent with no recorded PR. None when every parent has one."""
    missing = next((p for p in graph.get(phase) or [] if p not in opened), None)
    return None if missing is None else f"parent phase '{missing}' has no PR yet, so the PR of phase '{phase}' is held"


def pr_title(initiative: str, phase: str) -> str:
    return f"{initiative}: phase {phase}"


def pr_body(initiative: str, phase: str, graph: Mapping[str, Sequence[str]], base: str) -> str:
    """The body names the base and any parent beyond the first, whose branches the base does not carry."""
    lines = [f"Phase {phase} of {initiative}, stacked on {base}. A draft: a person marks it ready."]
    others = list(graph.get(phase) or [])[1:]
    if others:
        lines.append("Also needs phase(s): " + ", ".join(f"{p} ({stacked_head(initiative, p)})" for p in others))
    return "\n\n".join(lines)


def open_stacked_pr(
    ctx: Ctx, phase: str, graph: Mapping[str, Sequence[str]]
) -> tuple[dict[str, object] | None, str]:
    """Edge. Publish the phase branch, then reuse its PR or open a draft one. (phase_pr, "") or (None, why not)."""
    head = stacked_head(ctx.initiative_id, phase)
    base = stacked_base(phase, graph, ctx.initiative_id, ctx.default_ref)
    if warning := publish_branch(ctx, head):
        return None, warning
    known, found = existing_pr(ctx, head)
    if not known:
        return None, f"could not check for an existing PR, so none was opened: {found}"
    if found:
        return {"url": found, "head": head, "base": base, "draft": True}, ""
    ok, detail = open_review_pr(
        ctx, title=pr_title(ctx.initiative_id, phase), body=pr_body(ctx.initiative_id, phase, graph, base),
        head=head, base=base, draft=True,
    )
    if not ok:
        return None, f"PR for {head} failed: {detail}"
    return {"url": detail, "head": head, "base": base, "draft": True}, ""
