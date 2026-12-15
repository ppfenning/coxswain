"""The chair's side of the initiative review (D2), pure: when a new-model initiative's review is queued, and what a
`revise` round has the chair write.

A new-model initiative whose landing record reads `assembled` (every phase merged into its initiative branch, and no
pull request yet) is reviewed as a whole before that pull request opens (`harness.initiative_review`). For each, the
chair plans:

- `insert`: its one `initiative_review` row, under the reserved phase `initiative_review.QUEUE_PHASE`, once, with what
  its phases' rows require of a worker (the repository, and docker while the lane-prerequisite gate is on);
- `revise_initiative`, once the row finished `revised`: the revision phase the round asked for (`revise-<round>`), as
  one task row (the reviewers' asks, from the round's revision) and its `build` queue row, cut from the merged
  initiative branch, both written in one transaction (`store_api.phase_changes_on`);
- `rereview`, once that revision phase has merged and the initiative is assembled again: the same row claimable
  again, in the same episode, so the next round counts towards the episode's cap and never starts it afresh;
- `reopen` of a row withdrawn while its initiative was held, once nothing holds it (no episode ends);
- `reopen` of a row finished `approved`, `failed` or `quarantined` once the initiative branch has moved from the tip
  its last round reviewed (`review_tip`, the tip the lander's gate last judged): a fix merged, or the lander took
  the parent forward and pushed it rather than open the pull request at a tip the suite never ran at. The pull
  request may be open already (`pr_open`): a refresh, a phase merge or a fix moved its head, and it waits, a draft,
  for a fresh suite there (`lander_review`, "wait for fresh"). The reopen ends the episode
  (`store_phases._close_episode`), so the review and the suite run again, afresh, at the new tip;
- for a row finished `quarantined`, the triage task: one task (`initiative_review.fix_phase`, `fix-<round>`), written
  `quarantined` with the round's reason as L6's review quarantine marks a phase's tasks (`MARK_KEY`), so the
  chair's triage reads it as the review's and proposes a fix (the task goes to build as a phase of its own, merges,
  moves the tip, and the review runs again) or an operator's action. Nothing else lifts the gate's quarantine hold:
  an operator's release decides again at the same tip, and says the same, until something has changed.

Otherwise an approved, quarantined or failed review is the lander's to act on (`lander_review.pr_gate`). A ready
review row whose initiative becomes held is withdrawn by `chair_phase_queue.changes`, as any row is.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import cast

from agent_tools.chair_phase_quarantine import MARK_KEY
from core import landing_record as lr
from harness import initiative_review, phase_pick, review_loop

Row = Mapping[str, object]
type Key = tuple[str, str]
type Placer = Callable[[Sequence[Row]], Mapping[Key, tuple[int, int]]]

__all__ = ["queue_rows", "review_changes", "revision_change", "triage_change"]

_SETTLED = frozenset({"approved", "failed", "quarantined"})  # finished outcomes a moved tip reviews again
# Every phase merged: no pull request yet, or one open whose head must pass the suite again before it lands.
_WHOLE = frozenset({"assembled", "pr_open"})


def _tasks_of(tasks: Sequence[Row], initiative: str) -> list[dict[str, object]]:
    """The initiative's task rows (`store_phases.task_commits`) as the landing record reads tasks: id, phase, state."""
    return [{"id": str(t.get("task_id") or t.get("id") or ""), "phase": str(t.get("phase") or ""),
             "state": str(t.get("state") or "")}
            for t in tasks if str(t.get("initiative")) == initiative]


def _repo_of(stored: Sequence[Row], initiative: str) -> str:
    """The repository the initiative's phase rows name."""
    own = [r for r in stored if str(r.get("initiative")) == initiative and r.get("kind") != initiative_review.KIND]
    return next((str(r.get("repo") or "") for r in own if r.get("repo")), "")


def _unplaced(rows: Sequence[Row]) -> dict[Key, tuple[int, int]]:
    """The placer of a caller with no queue to order against: every row keeps the band and seq it was built with."""
    return {}


def _row_of(change: Row) -> dict[str, object] | None:
    """The queue row a change writes: the change itself for an insert or a reopen, its `row` for a revision."""
    row = change.get("row", change if "band" in change else None)
    return cast("dict[str, object] | None", row)


def queue_rows(changes: Sequence[Row]) -> list[dict[str, object]]:
    """Pure. The queue rows `changes` write (an insert, a reopen, a revision's build row): what the order places."""
    return [row for c in changes if (row := _row_of(c)) is not None]


def _placed(change: dict[str, object], placed: Mapping[Key, tuple[int, int]]) -> dict[str, object]:
    row = _row_of(change)
    at = None if row is None else placed.get((str(row.get("initiative")), str(row.get("phase"))))
    if row is None or at is None:
        return change
    moved: dict[str, object] = {**row, "band": at[0], "seq": at[1]}
    return {**change, "row": moved} if "row" in change else moved


def revision_change(initiative: str, number: int, revision: Mapping[str, object], branch: str, repo: str,
                    requires: Sequence[str]) -> dict[str, object]:
    """Pure. The `revise_initiative` change for initiative review round `number`: the revision phase's one task row
    (id and phase `initiative_review.revision_phase(number)`, the round's revision task's title, body and surfaces)
    and that phase's `build` queue row, cut from `branch`, the merged initiative branch. The row's band and seq are
    provisional: `review_changes` has the phase queue's order place them."""
    phase = initiative_review.revision_phase(number)
    surfaces = revision.get("surfaces")
    return {
        "op": initiative_review.REVISE_OP, "initiative": initiative, "phase": phase,
        "task": {"task_id": phase, "kind": "task", "phase": phase, "state": "ready", "needs": [],
                 "title": str(revision.get("title") or f"Revise {initiative} after initiative review round {number}"),
                 "surfaces": [str(s) for s in cast("list[object]", surfaces)] if isinstance(surfaces, list) else [],
                 "body": str(revision.get("body") or f"Initiative review round {number} asked for one revision."),
                 "extra": {"revision_of": {"review": initiative_review.KIND, "round": number}}},
        "row": {"initiative": initiative, "phase": phase, "kind": "build", "repo": repo, "base_ref": branch,
                "requires": list(requires), "band": 1, "seq": 0,
                "reason": f"initiative review round {number} asked for this revision"},
    }


def triage_change(initiative: str, number: int, reason: str, run: str) -> dict[str, object]:
    """Pure. The quarantine of initiative review round `number`, for triage: one task (`initiative_review.fix_phase`)
    written `quarantined`, its body the round's reason, its `extra` marked as L6's review quarantine marks a phase's
    tasks (`MARK_KEY`: cause `review`, the reason, the run), with no queue row: a ready task is wanted by the queue as
    any phase's is, and the lane cuts it from the initiative branch. Written as a `revise_initiative` change, so a
    repeat, or a person who filed the task first, changes nothing (`store_api._revision_on`)."""
    phase = initiative_review.fix_phase(number)
    why = reason or f"the initiative review quarantined {initiative} in round {number}"
    return {
        "op": initiative_review.REVISE_OP, "initiative": initiative, "phase": phase,
        "task": {"task_id": phase, "kind": "task", "phase": phase, "state": "quarantined", "needs": [],
                 "title": f"Fix {initiative} after initiative review round {number} quarantined it", "surfaces": [],
                 "body": f"Initiative review round {number} quarantined {initiative}: {why}",
                 "extra": {"revision_of": {"review": initiative_review.KIND, "round": number},
                           MARK_KEY: {"cause": review_loop.REVIEW_CAUSE, "reason": why, "run": run}}},
    }


def review_changes(records: Sequence[Mapping[str, object]], tasks: Sequence[Row], stored: Sequence[Row],
                   rounds: Mapping[str, Sequence[Mapping[str, object]]],
                   requires: Callable[[str], list[str]], withheld: Collection[str] = (),
                   place: Placer = _unplaced) -> list[dict[str, object]]:
    """Pure. The phase-queue changes the initiative reviews need, as the module docstring says. `records` are the
    landing records of the tick's phase initiatives, `tasks` their task rows, `stored` the phase queue, `rounds` each
    initiative's own review rounds (phase '', every episode's), `requires` what a row of an initiative's repository
    requires (`chair_phase_queue.requirements`); an initiative in `withheld`, or whose record is held, gets nothing.
    `place` is the phase queue's order (`chair_phase_queue.placements`), asked once for every row the changes write, so
    a review or revision row takes its band and seq as a build phase does: priority, then first seen, inside its band."""
    rows = {str(r.get("initiative")): r for r in stored if str(r.get("phase")) == initiative_review.QUEUE_PHASE}
    out: list[dict[str, object]] = []
    for found in sorted(records, key=lambda r: str(r.get("initiative") or "")):
        record = cast("lr.LandingRecord", found)
        initiative = str(record.get("initiative") or "")
        if lr.record_lane_model(record) != lr.NEW_MODEL or initiative in withheld or record.get("state") == "retired":
            continue  # a retired record queues nothing, whatever its finished review row says
        row, own = rows.get(initiative), rounds.get(initiative) or ()
        held = review_loop.episode(review_loop.rounds_of(own))
        last = held[-1] if held else None
        if row is not None and row.get("state") == "finished" and row.get("outcome") == "quarantined" \
                and last is not None and last.verdict == "quarantine" and not lr.holds_merges(record.get("held")) \
                and not any(t["phase"] == initiative_review.fix_phase(last.number) for t in _tasks_of(tasks, initiative)):
            out.append(triage_change(initiative, last.number, last.reason, str(row.get("run_id") or "")))
        if record.get("held"):
            continue
        state = lr.initiative_state(record, _tasks_of(tasks, initiative))
        repo = _repo_of(stored, initiative)
        branch = str(record.get("branch") or "")
        tip = str((record.get("review_tip") or {}).get("tip") or "")
        reviewed = initiative_review.reviewed_tip(own)
        if row is None:
            if state == "assembled":
                out.append({"op": "insert", "initiative": initiative, "phase": initiative_review.QUEUE_PHASE,
                            "kind": initiative_review.KIND, "repo": repo, "base_ref": branch,
                            "requires": requires(repo), "band": 1, "seq": 0,
                            "reason": f"{initiative} is assembled: every phase merged into {branch}"})
        elif row.get("state") == "finished" and row.get("outcome") == "revised" and last is not None \
                and last.verdict == "revise":
            phase = initiative_review.revision_phase(last.number)
            if not any(t["phase"] == phase for t in _tasks_of(tasks, initiative)):
                out.append(revision_change(initiative, last.number, last.revision, branch, repo, requires(repo)))
            elif state in _WHOLE:
                out.append({"op": initiative_review.REREVIEW_OP, "initiative": initiative,
                            "phase": initiative_review.QUEUE_PHASE, "epoch": row.get("claim_epoch", 0),
                            "reason": f"{phase} merged into {branch}: round {last.number + 1} reviews it"})
        elif row.get("state") == "finished" and row.get("outcome") in _SETTLED and state in _WHOLE \
                and tip and reviewed and tip != reviewed:
            out.append({"op": "reopen", "initiative": initiative, "phase": initiative_review.QUEUE_PHASE,
                        "epoch": row.get("claim_epoch", 0), "requires": requires(repo), "band": 1, "seq": 0,
                        "reason": f"{branch} moved from {reviewed[:12]}, where round {last.number if last else '?'} "
                                  f"reviewed it, to {tip[:12]}: the review and the suite run again there"})
        elif row.get("state") == "cancelled" and state == "assembled":
            out.append({"op": "reopen", "initiative": initiative, "phase": initiative_review.QUEUE_PHASE,
                        "epoch": row.get("claim_epoch", 0), "requires": requires(repo), "band": 1, "seq": 0,
                        "reason": "nothing holds its initiative any more"})
        elif row.get("state") == "waiting" and state in _WHOLE and not phase_pick.review_held(row, stored, tasks):
            out.append({"op": "release", "initiative": initiative, "phase": initiative_review.QUEUE_PHASE,
                        "reason": "the rows it waited behind are finished: it is ready to review"})
    placed = place(queue_rows(out))
    return [_placed(c, placed) for c in out]
