"""Stacked phase PRs: every phase of an epic gets its own draft PR, based on the phase below it.

The core is pure and takes a phase graph: a mapping of phase to its parent phases, in declared phase order. Two edges
ask the forge: `opened_parents` finds which parents already have a PR, and `open_stacked_pr` publishes the phase
branch and opens, or finds, its PR."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

from core.landing import is_initiative, resolve_phase_prs
from harness.epic_branches import existing_pr, open_review_pr
from harness.epic_context import Ctx
from harness.epic_phase_branch import publish_branch


def stacks_phase_prs(ctx: Ctx) -> bool:
    """Stacking runs only on initiative landing with `landing_areas.phase_prs: stacked`; any other `land_at` merges."""
    return is_initiative(ctx.land_at) and resolve_phase_prs(ctx.cartridge) == "stacked"


def declared_graph(order: Sequence[str], parents: Mapping[str, Collection[str]]) -> dict[str, list[str]]:
    """Each phase's parents, sorted into the declared phase `order`; a parent the order omits follows, by name."""
    rank = {p: i for i, p in enumerate(order)}
    return {
        phase: sorted(ps, key=lambda p: (rank.get(p, len(rank)), p)) for phase, ps in parents.items()
    }


def _carried(phase: str, graph: Mapping[str, Sequence[str]]) -> set[str]:
    """`phase` and every phase below it: the phases whose work the branch of `phase` carries."""
    seen: set[str] = set()
    todo = [phase]
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo.extend(graph.get(p) or [])
    return seen


def stacked_parent(phase: str, graph: Mapping[str, Sequence[str]]) -> str | None:
    """The parent to stack on: one no other parent carries, directly or through further parents, first in declared
    order. In a chain that is the last parent, whose branch carries the rest; None for a root phase."""
    parents = list(graph.get(phase) or [])
    below = {c for q in parents for c in _carried(q, graph) if c != q}
    return next((p for p in parents if p not in below), None)


def uncarried_parents(phase: str, graph: Mapping[str, Sequence[str]]) -> list[str]:
    """The parents of `phase` whose work the branch it is stacked on does not carry, in declared order."""
    top = stacked_parent(phase, graph)
    carried = _carried(top, graph) if top else set[str]()
    return [p for p in graph.get(phase) or [] if p not in carried]


def stacked_base(
    phase: str, graph: Mapping[str, Sequence[str]], branch: Callable[[str], str], default_ref: str
) -> str:
    """The default branch for a root phase, else the branch of its stacked parent; `branch` names a phase's branch."""
    top = stacked_parent(phase, graph)
    return branch(top) if top else default_ref.removeprefix("origin/")


def recorded_prs(records: Iterable[Mapping[str, object]]) -> set[str]:
    """The phases whose record carries a phase PR."""
    return {str(r.get("phase")) for r in records if r.get("phase_pr")}


def hold_reason(phase: str, graph: Mapping[str, Sequence[str]], opened: Collection[str]) -> str | None:
    """Why `phase` may not open its PR yet: the first parent with no PR. None when every parent has one.
    A guard for a resumed run, where a parent counted complete may have no PR; a fresh run never builds a child first."""
    missing = next((p for p in graph.get(phase) or [] if p not in opened), None)
    return None if missing is None else f"parent phase '{missing}' has no PR yet, so the PR of phase '{phase}' is held"


def pr_body(
    initiative: str, phase: str, graph: Mapping[str, Sequence[str]], base: str, branch: Callable[[str], str]
) -> str:
    """The body names the base and every parent whose work the base does not carry."""
    lines = [f"Phase {phase} of {initiative}, stacked on {base}. A draft: a person marks it ready."]
    others = uncarried_parents(phase, graph)
    if others:
        lines.append("Also needs phase(s): " + ", ".join(f"{p} ({branch(p)})" for p in others))
    return "\n\n".join(lines)


def found_prs(lookups: Mapping[str, tuple[bool, str]]) -> set[str]:
    """The phases whose forge lookup `(known, url)` found a PR. An unknown lookup carries error text, not a PR."""
    return {phase for phase, (known, url) in lookups.items() if known and url}


def pr_record(url: str, head: str, base: str, *, opened_here: bool) -> dict[str, object]:
    """The phase PR record. `draft` is claimed only for a PR opened here; a found PR's state was not checked."""
    record: dict[str, object] = {"url": url, "head": head, "base": base}
    return {**record, "draft": True} if opened_here else record


def opened_parents(ctx: Ctx, phase: str, graph: Mapping[str, Sequence[str]], recorded: Collection[str]) -> set[str]:
    """Edge. The parents of `phase` with a PR: those `recorded` in this run, and any other whose branch the forge
    already has a PR for, as one opened by an earlier run or for a parent outside this run."""
    asked = [p for p in graph.get(phase) or [] if p not in recorded]
    return set(recorded) | found_prs({p: existing_pr(ctx, ctx.phase_branch(p)) for p in asked})


def open_stacked_pr(
    ctx: Ctx, phase: str, graph: Mapping[str, Sequence[str]]
) -> tuple[dict[str, object] | None, str]:
    """Edge. Publish the phase branch, then reuse its PR or open a draft one. (phase_pr, "") or (None, why not)."""
    head = ctx.phase_branch(phase)
    base = stacked_base(phase, graph, ctx.phase_branch, ctx.default_ref)
    if warning := publish_branch(ctx, head):
        return None, warning
    known, found = existing_pr(ctx, head)
    if not known:
        return None, f"could not check for an existing PR, so none was opened: {found}"
    if found:
        return pr_record(found, head, base, opened_here=False), ""
    ok, detail = open_review_pr(
        ctx, title=f"{ctx.initiative_id}: phase {phase}",
        body=pr_body(ctx.initiative_id, phase, graph, base, ctx.phase_branch), head=head, base=base, draft=True,
    )
    if not ok:
        return None, f"PR for {head} failed: {detail}"
    return pr_record(detail, head, base, opened_here=True), ""
