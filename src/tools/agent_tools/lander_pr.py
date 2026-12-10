"""The new model's one pull request, from the lander's side: its push and opening at the tip the suite passed at
(`open_at`, `push_and_open`), its title and body (`pr_text`), its draft or ready mark while its head is stale or fresh
(`mark_open_pr`), and the tip the gate judges (`gate_tip`).

Split out of `lander` to keep it under the module limit. It takes `lander_base`'s ports and never imports `lander`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_tools import lander_review
from agent_tools.lander_base import (
    LandMeta,
    Outcome,
    Ports,
    Row,
    fetch_origin,
    ports_repo,
    publish_initiative,
    record_text,
)
from core import landing_record as lr
from core.jsontypes import is_mapping
from core.landing import TemplateError, initiative_pr_reference, initiative_pr_title
from harness import landing_git as lg
from harness import landing_store as ls

__all__ = ["draft_before_push", "gate_tip", "mark_open_pr", "open_at", "pr_body", "pr_text", "push_and_open"]


def draft_before_push(ports: Ports, repo: Path, initiative: str) -> tuple[str | None, list[str]]:
    """Edge, called under the initiative's branch lease right before a push that moves the head of its open new-model
    pull request (a phase merge, a refresh). The pull request is made a draft and the record keeps `pr.stale`, so the
    forge refuses to merge it from the moment the new head is visible until a suite passes there (`mark_open_pr` marks
    it ready). (why the push is refused, or None; events). None when the push may go: an old-model record, no open
    pull request, or the draft taken. Refused when the forge would not take the draft: a head pushed without it could
    be merged untested. A refusal is counted with `mark_pr`'s (`lander_review.mark_refused`), so one that keeps coming
    is told once."""
    record = ls.get_record(ports.conn, initiative)
    if record is None or lr.record_lane_model(record) != lr.NEW_MODEL or record.get("state") == "landed":
        return None, []
    pr = record.get("pr") or {}
    if not pr.get("url"):
        return None, []
    branch = record_text(record, "branch")
    ok, why = ports.forge.mark_draft(repo, branch)
    if not ok:
        told = lander_review.mark_refused(ports.conn, record, "draft", why, ports.now(), ports.notify)
        return (f"push of {branch} refused: its open pull request could not be made a draft first ({why}); "
                "a head pushed without it could be merged before a suite passed there"), told
    if pr.get("stale") and not pr.get("mark_refused"):
        return None, []
    ls.put_record(ports.conn, {**record, "pr": {**lander_review.without_refusals(pr), "stale": True}, "updated_at": ports.now()})
    head = lg.rev(repo, f"refs/heads/{branch}") or ""
    return None, [] if pr.get("stale") else [f"{initiative}: the pull request is a draft: its head {head[:12]} has no passing suite"]


def pr_body(meta: LandMeta, record: lr.LandingRecord, tasks: Sequence[Row], reference: str | None) -> str:
    """The one pull request's body: the initiative, a block per phase with its tasks, and the issue line."""
    initiative = meta.get("initiative") or {}
    parents = lr.phase_parents(tasks)
    lines = [str(initiative.get("summary") or initiative.get("title") or record_text(record, "initiative")).strip(), ""]
    for phase in lr.merge_order(parents) or sorted(parents, key=lr.natural_key):
        own = [t for t in lr.phase_tasks(tasks, phase) if t.get("state") != "dropped"]
        if not own:
            continue
        lines.append(f"### {phase}")
        lines += [f"- {t.get('title') or t['id']} (`{t['id']}`)" for t in own]
        lines.append("")
    if reference:
        lines += [reference, ""]
    return "\n".join(lines).rstrip() + "\n"


def gate_tip(repo: Path, branch: str) -> str | None:
    """Edge. The initiative branch's tip the new model's gate judges (`lander_review`): origin's copy, as the review
    and the suite read it; this clone's own when there is no origin. None when origin cannot be read."""
    origin_ref, unreadable = fetch_origin(repo, branch)
    if unreadable:
        return None
    return lg.rev(repo, origin_ref) if origin_ref else lg.rev(repo, f"refs/heads/{branch}")


def open_at(ports: Ports, record: lr.LandingRecord, tasks: Sequence[Row], meta: LandMeta, repo: Path,
             refs: tuple[str, str], note: str, approved: str) -> tuple[lr.LandingRecord, list[str]] | Outcome:
    """The new model's push and pull request, under the branch's lease, so no phase merge lands meanwhile: only when
    the branch and origin's copy are both still at `approved`, the tip the suite passed at (`lander_review.
    refresh_step`). No ticket checks run here: the suite at that very tip is the gate. A moved branch is pushed when
    only the parent merge moved it (else this clone goes back to origin's copy, which the next pass fetches), the move
    is recorded for the chair to queue the review and the suite again (`lander_review.moved`), and the land waits."""
    branch, initiative = refs[0], record_text(record, "initiative")
    ident = ls.item_id(ls.INITIATIVE_LAND, initiative)
    local, origin = lg.rev(repo, f"refs/heads/{branch}"), gate_tip(repo, branch)
    moves = int((record.get("review_tip") or {}).get("moves") or 0)
    step = lander_review.refresh_step(approved, local, origin, moves)
    if step.action == "open":
        return push_and_open(ports, record, tasks, meta, repo, refs, note, approved)
    if step.push and (dropped := lg.missing_from(repo, branch, lr.recorded_shas(record))):
        return Outcome("failed", ident, f"refused to push {branch}: it lacks recorded commit(s) {', '.join(s[:12] for s in dropped)}")
    refused, drafted = draft_before_push(ports, repo, initiative) if step.push else (None, [])
    if refused:
        if local and origin and local != origin:  # nothing was pushed: back to origin's copy, so the next pass refreshes again
            lg.git(repo, "update-ref", "-m", "lander: the draft was refused; nothing was pushed", f"refs/heads/{branch}", origin, local)
        return Outcome("waiting", ident, refused, tuple(drafted))
    if step.push and (refused := publish_initiative(ports, repo, branch)):
        return Outcome("waiting", ident, refused, tuple(drafted))
    if not step.push and local and origin and local != origin:
        lg.git(repo, "update-ref", "-m", "lander: origin moved; the next pass fetches it", f"refs/heads/{branch}", origin, local)
    tip = str((local if step.push else origin) or approved)
    moved = lander_review.moved(ports.conn, record, step, tip, ports.now(), ports.notify)
    return Outcome("waiting", ident, step.reason, (*drafted, *moved))


def pr_text(meta: LandMeta, record: lr.LandingRecord, tasks: Sequence[Row], parent: str) -> tuple[str, str] | str:
    """The pull request's title and body (without the gate's line), or why the cartridge's templates cannot make them."""
    initiative = record_text(record, "initiative")
    try:
        cartridge: Mapping[str, object] = meta.get("cartridge") or {}
        own: Mapping[str, object] = meta.get("initiative") or {"id": initiative}
        title = initiative_pr_title(cartridge, own, parent, meta.get("epic_issue"))
        return title, pr_body(meta, record, tasks, initiative_pr_reference(cartridge, own, parent, meta.get("epic_issue")))
    except TemplateError as exc:
        return str(exc)


def mark_open_pr(ports: Ports, initiative: str, gate: lander_review.Decision, head: str) -> list[str]:
    """An open new-model pull request made a draft while its head has no passing suite, ready once it has, and its
    body naming the sha the suite last passed at (`lander_review.freshness`, `mark_pr`)."""
    record = ls.get_record(ports.conn, initiative) or {}
    fresh = lander_review.freshness(gate, head, record.get("pr") or {})
    if not fresh.report or not (record.get("pr") or {}).get("url"):
        return []
    text = pr_text(ports.meta(initiative), record, ports.tasks(initiative), record_text(record, "parent"))
    if isinstance(text, str):
        return [f"{initiative}: the pull request's body cannot be made: {text}"]
    return lander_review.mark_pr(ports.conn, ports.forge, ports_repo(ports, record), record, fresh, text, ports.now(),
                                 ports.notify)


def _existing_pr_url(ports: Ports, repo: Path, first: object) -> tuple[str | None, str]:
    """Resolve the first entry of `find_open_prs` to a canonical PR web URL, or `(None, reason)` when an integer PR
    number could not be resolved through the forge."""
    number: int | None = None
    if is_mapping(first):
        if first.get("url"):
            return str(first["url"]), ""
        raw_num = first.get("number")
        if isinstance(raw_num, int) and not isinstance(raw_num, bool):
            number = raw_num
        elif isinstance(raw_num, str) and raw_num.isdigit():
            number = int(raw_num)
        else:
            return None, f"open pull request entry lacks a url or number: {first!r}"
    elif isinstance(first, int) and not isinstance(first, bool):
        number = first
    elif isinstance(first, str) and first.isdigit():
        number = int(first)
    else:
        return str(first), ""
    resolver = getattr(ports.forge, "pr_url", None)
    resolved = resolver(repo, number) if callable(resolver) else None
    if isinstance(resolved, str) and resolved:
        return resolved, ""
    return None, f"could not resolve URL for open pull request #{number}"


def push_and_open(ports: Ports, record: lr.LandingRecord, tasks: Sequence[Row], meta: LandMeta, repo: Path,
                   refs: tuple[str, str], note: str, passed: str = "") -> tuple[lr.LandingRecord, list[str]] | Outcome:
    """Push the initiative branch (refused when it lacks a recorded sha) and open its pull request, or find it open.
    On the new model `passed` is the tip the suite passed at, which the record keeps (`lander_review.opened`)."""
    (branch, parent), initiative = refs, record_text(record, "initiative")
    ident, recorded = ls.item_id(ls.INITIATIVE_LAND, initiative), lr.recorded_shas(record)
    dropped = lg.missing_from(repo, branch, recorded)
    if dropped:  # guard before any push: nothing the record names may be missing from what goes to origin
        return Outcome("failed", ident, f"refused to push {branch}: it lacks recorded commit(s) {', '.join(s[:12] for s in dropped)}")
    pushed, why = ports.forge.push(repo, branch)
    if not pushed:
        return Outcome("failed", ident, f"push of {branch} failed: {why}")
    text = pr_text(meta, record, tasks, parent)
    if isinstance(text, str):
        return Outcome("failed", ident, text)
    title, base_body = text
    existing = ports.forge.find_open_prs(repo, branch)
    if isinstance(existing, str):
        return Outcome("waiting", ident, f"could not ask the forge about {branch}: {existing}")
    if existing:
        url, why = _existing_pr_url(ports, repo, existing[0])
        if url is None:
            return Outcome("waiting", ident, f"{why} on {branch}")
        events = [f"found the open pull request for {branch}: {url}"]
        created = False
    else:
        ok, url = ports.forge.open_pr(repo, title, base_body + (f"\n{note}\n" if note else ""), head=branch, base=parent)
        if not ok:
            return Outcome("failed", ident, f"pull request for {branch} was not opened: {url}")
        events = [f"opened the pull request for {initiative}: {url}"]
        created = True
    # A pull request found open keeps what the record says of it (a draft stays stale until `mark_open_pr` marks it
    # ready) and its moves; only one opened here starts fresh, at the tip the suite passed at.
    pr: lr.PullRequest = {**(record.get("pr") or {}), "url": url, "title": title, "head": branch, "base": parent}
    if passed and created:  # the new model: where the suite passed is kept, and its moves are counted afresh
        fresh, review_tip = lander_review.opened(record, passed)
        pr, record = {**pr, **fresh}, {**record, "review_tip": review_tip}
    updated = lr.with_state({**record, "state": "assembled"} if record.get("state") != "pr_open" else record, "pr_open", ports.now(), pr=pr)
    ls.put_record(ports.conn, updated)
    return updated, events
