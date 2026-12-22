"""A phase quarantined at its revision cap whose branch gains a commit of its own afterwards gets one final review on
the new tip (`cap_tip_moved`, `chair_phase_queue.final_reviews`, `review_loop.FINAL_REVIEW`). Real Postgres, a local
bare origin, the real `cox worker` and `cox chair`, on `test_phase_lane.py`'s machine (`lane_machine`).

Reviewers that always revise quarantine the phase in round 3 with the revision budget spent. A chair pass with the
branch unchanged leaves it quarantined with its reason. Then a commit carrying the phase's trailers is pushed to the
phase branch, as an operator answering the review would. Two cases, each on a phase of its own capped that way:

- the chair's own route: the next `cox chair run --once` reads the quarantine's rounds, fetches the branch and queues
  the phase for its final review (a `final review` row, not a new episode); the worker runs exactly one round (5) on
  the new tip, which approves, and the chair approves the tasks. A pass after that queues nothing more.
- the operator's route: `cox worker reopen <initiative>/<phase>` queues that same review at once, without a tick."""

from __future__ import annotations

from smoke import plan
from smoke import test_phase_lane as lanes
from smoke.test_phase_lane import APPROVE, BRANCH, INITIATIVE, PHASE, Worker, _answers, _row
from smoke.test_phase_review import REVISE, _build, _phase_steps, _rounds, _tasks

lane_machine = lanes.lane_machine  # the machine this test requests, as a fixture of this module too

CAPPED = f"the phase review quarantined it in round 3: revision budget spent: {REVISE['rationale']}"
REVISED = [(1, "revise"), (2, "revise"), (3, "quarantine")]
FINAL = [*REVISED, (4, "final review")]


def _tick(sandbox) -> str:
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    return tick.stdout


def _push_answer(sandbox, repo) -> str:
    """One commit of the phase's own, pushed to the phase branch after the quarantine; its sha."""
    answer = sandbox.home / "answer"
    sandbox.git(repo.path.parent, "clone", "--quiet", "--branch", BRANCH, str(repo.origin), str(answer))
    path = answer / "notes" / "answer.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("the helper is written once\n", encoding="utf-8")
    sandbox.git(answer, "add", "-A")
    sandbox.git(answer, "commit", "--quiet", "-m", f"Answer round 3 of {PHASE}\n\nCox-Initiative: {INITIATIVE}\n"
                                                  f"Cox-Phase: {PHASE}\nCox-Kind: build\n")
    sandbox.git(answer, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
    return sandbox.git(answer, "rev-parse", "HEAD")


def _capped(lane_machine) -> tuple:
    """Run the phase to its cap quarantine in round 3 and let one pass settle it with the branch unchanged. Returns
    the machine's (sandbox, repo, worker name, worker environment, launchable)."""
    sandbox, repo, name, env, _, launchable = lane_machine
    answers = _answers({"t1": 1, "t2": 1, "t3": 1}, review=REVISE)  # rounds 1 to 3 revise
    for n in (1, 2):
        answers[f"build@{PHASE}-rev-{n}"] = _build(plan.new_file_patch(f"notes/rev-{n}.txt", f"rev {n}"), [f"notes/rev-{n}.txt"])
    launchable.scripted(answers)
    out = Worker(sandbox, env, "once", "--name", name).finished(timeout=420)
    assert f"finished quarantined: {CAPPED}" in out, out

    # The branch has not moved: the pass quarantines the tasks and leaves the phase as it is, with its reason.
    _tick(sandbox)
    row = _row(sandbox)
    assert (row["state"], row["outcome"], row["reason"]) == ("finished", "quarantined", CAPPED), row
    assert [r[:2] for r in _rounds(sandbox)] == REVISED
    return sandbox, repo, name, env, launchable


def test_the_chair_queues_a_cap_quarantine_whose_branch_gained_a_phase_commit_and_it_is_reviewed_once_more(lane_machine):
    sandbox, repo, name, env, launchable = _capped(lane_machine)

    answer = _push_answer(sandbox, repo)
    _tick(sandbox)  # the chair's own pass: no `cox worker reopen`
    row = _row(sandbox)
    assert (row["state"], row["attempts"]) == ("ready", 0), row
    assert row["reason"].startswith(f"the branch moved to {answer[:12]} after round 3"), row
    assert [r[:2] for r in _rounds(sandbox)] == FINAL

    launchable.scripted({f"review_phase@{PHASE}-review-5": APPROVE})
    again = Worker(sandbox, env, "once", "--name", name).finished(timeout=300)
    row = _row(sandbox)
    assert "finished approved: the phase review approved it in round 5" in again, again
    assert (row["state"], row["outcome"]) == ("finished", "approved"), row
    rounds = _rounds(sandbox)
    assert [r[:2] for r in rounds] == [*FINAL, (5, "approve")]
    assert rounds[4][4] == answer  # reviewed on the new tip
    assert _phase_steps(sandbox, row["run_id"]) == ["phase/smoke/5", "phase/review/5"]  # one round, nothing built

    _tick(sandbox)
    assert {t: v[0] for t, v in _tasks(sandbox).items()} == {"t1": "approved", "t2": "approved", "t3": "approved"}
    _tick(sandbox)  # a pass with nothing new queues nothing
    assert (_row(sandbox)["state"], len(_rounds(sandbox))) == ("finished", 5)


def test_worker_reopen_queues_the_final_review_of_a_cap_quarantine_whose_branch_moved(lane_machine):
    sandbox, repo, *_ = _capped(lane_machine)

    answer = _push_answer(sandbox, repo)
    reopened = sandbox.cox("worker", "reopen", f"{INITIATIVE}/{PHASE}", "--reason", "answered", timeout=120)
    assert reopened.returncode == 0, reopened.stdout + reopened.stderr
    assert "queued for one final review" in reopened.stdout, reopened.stdout
    row = _row(sandbox)
    assert (row["state"], row["attempts"]) == ("ready", 0), row
    assert row["reason"].startswith(f"the branch moved to {answer[:12]} after round 3"), row
    assert [r[:2] for r in _rounds(sandbox)] == FINAL
