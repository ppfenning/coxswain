"""L6, the phase review loop, end to end: the phase lane reviews its own phase once its smoke has passed, builds the one
revision task a `revise` round asks for, smokes and reviews again, and finishes on the round that approves or
quarantines it; the chair then approves or quarantines the phase's tasks. Real Postgres, a local bare origin, the real
`cox worker` and `cox chair`; the scripted runner stands in for the model, its phase reviewer keyed by round
(`review_phase@<phase>-review-<round>`), so a round the test did not expect fails the run.

The machine is `test_phase_lane.py`'s (`lane_machine`): three tasks t1, t2 and t3 (t3 needing both) of phase p1, each
adding `notes/<task>.txt`. The cases share it two to a test, since each run of the machine costs about a minute:
- a duplicated helper revised away in round 1, approved in round 2; then a task added to the approved phase, which the
  chair reopens, and whose new episode is reviewed afresh and quarantined in its first round for missing the goal;
- reviewers that always revise, stopped after round 3 with the revision budget spent;
- the same, but round 3 asks only for fat: the phase is approved and the round's reason lists what was left.
- the initiative review's row reopened by the chair beside a ready fix phase row, which it leaves `waiting` and
  releases to `ready` once the fix row is finished (on `test_initiative_review.py`'s machine).
"""

from __future__ import annotations

from runner.scripted import TREE
from smoke import plan
from smoke import test_initiative_review as review
from smoke import test_phase_lane as lanes
from smoke.test_phase_lane import (
    APPROVE,
    BRANCH,
    INIT,
    INITIATIVE,
    PHASE,
    Worker,
    _answers,
    _approve_tasks,
    _clone_trace,
    _commits,
    _objects_since,
    _owner,
    _reviews,
    _row,
    _run_log,
    _steps,
)

lane_machine = lanes.lane_machine  # the machine these tests request, as a fixture of this module too

HELPER = "def helper(): ..."
REVISE = {"verdict": "revise", "rationale": "a helper is written twice",
          "findings": [{"charter_principle": "fat", "file": "lib/copy.py", "kind": "correctness",
                        "detail": "lib/copy.py repeats lib/helper.py: delete lib/copy.py"}]}
ONLY_FAT = {"verdict": "revise", "rationale": "the goal is met",
            "findings": [{"charter_principle": "A8", "file": "lib/copy.py", "kind": "fat", "detail": "delete lib/copy.py"}]}
REJECT = {"verdict": "reject", "findings": [],
          "rationale": "t4's note is written but nothing reads it: the phase's goal is missed"}
DELETE_COPY = (f"diff --git a/lib/copy.py b/lib/copy.py\ndeleted file mode 100644\n--- a/lib/copy.py\n+++ /dev/null\n"
               f"@@ -1 +0,0 @@\n-{HELPER}\n")


def _with_file(answers: dict, task: str, path: str, text: str) -> None:
    """Task `task`'s scripted build also adds `path` holding `text`."""
    build = answers[f"build@{task}"]
    build["patch"] += plan.new_file_patch(path, text)
    build["files_touched"].append(path)


def _build(patch: str, files: list[str]) -> dict:
    return {"patch": patch, "summary": "revised", "files_touched": files, "commands_run": []}


def _rounds(sandbox) -> list[tuple]:
    return [tuple(r) for r in _owner(
        sandbox, "SELECT round, verdict, reason, COALESCE(revision_json->>'id', ''), head_sha FROM review_rounds "
                 "WHERE initiative = %s AND phase = %s ORDER BY round", args=(INITIATIVE, PHASE))[0]]


def _phase_steps(sandbox, run_id: str) -> list[str]:
    """The run's phase steps by round, smoke before review (the store's clock is to the second, so two steps of one
    second tie; the lane's log, `_order`, shows the order they ran in)."""
    keyed = [s["step"].split("/") for s in _steps(sandbox, run_id) if s["step"].startswith("phase/")]
    return ["/".join(k) for k in sorted(keyed, key=lambda k: (int(k[2]), k[1] != "smoke"))]


def _order(log: str, *lines: str) -> list[int]:
    """Where each of `lines` first appears in the lane's log, each looked for after the one before."""
    at, out = 0, []
    for line in lines:
        at = log.index(line, at)
        out.append(at)
    return out


def _tasks(sandbox) -> dict[str, tuple]:
    rows = _owner(sandbox, "SELECT task_id, state, merged_commit, extra_json->'quarantine_mark' FROM work_items "
                           "WHERE initiative = %s AND kind = 'task' ORDER BY task_id", args=(INITIATIVE,))[0]
    return {r[0]: tuple(r[1:]) for r in rows}


def test_a_duplicated_helper_is_revised_away_and_a_reopened_phase_is_reviewed_afresh_and_quarantined(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    held_before = _objects_since(sandbox, repo.origin, [])
    answers = _answers({"t1": 1, "t2": 1, "t3": 1}, review=None)
    _with_file(answers, "t1", "lib/helper.py", HELPER)
    _with_file(answers, "t2", "lib/copy.py", HELPER)  # built in parallel with t1, it writes the same helper again
    answers[f"build@{PHASE}-rev-1"] = _build(DELETE_COPY, ["lib/copy.py"])
    answers[f"review_phase@{PHASE}-review-1"] = REVISE
    answers[f"review_phase@{PHASE}-review-2"] = APPROVE
    launchable.scripted(answers)
    out = Worker(sandbox, env, "once", "--name", name).finished(timeout=420)

    row = _row(sandbox)
    run_id = row["run_id"]
    assert "finished approved: the phase review approved it in round 2" in out, out
    assert (row["state"], row["outcome"], row["claim_epoch"], row["attempts"]) == ("finished", "approved", 1, 1), row
    commits = _commits(sandbox, repo.origin)
    # One revision commit, after the three tasks, carrying its round; the branch holds one copy of the helper.
    assert sorted(c["task"] for c in commits[:3]) == ["t1", "t2", "t3"] and {c["kind"] for c in commits[:3]} == {"task"}
    assert [(c["task"], c["kind"], c["run"]) for c in commits[3:]] == [(f"{PHASE}-rev-1", "revision", run_id)], commits
    files = sandbox.git(repo.origin, "ls-tree", "-r", "--name-only", BRANCH).split()
    assert "lib/helper.py" in files and "lib/copy.py" not in files, files
    assert sandbox.git(repo.origin, "log", "-1", "--format=%(trailers:key=Cox-Round,valueonly)", BRANCH).strip() == "1"
    # Round 1 at the tasks' tip asked for one revision task; round 2 at the revision's tip approved.
    assert [r[:2] + (r[3], r[4]) for r in _rounds(sandbox)] == [
        (1, "revise", f"{PHASE}-rev-1", commits[2]["sha"]), (2, "approve", "", commits[3]["sha"])]
    # The order inside the lane: smoke, review, the revision built and rolled up, smoke again (the round seam), review.
    assert _phase_steps(sandbox, run_id) == ["phase/smoke/1", "phase/review/1", "phase/smoke/2", "phase/review/2"]
    steps = {(s["task_id"], s["kind"]): s for s in _steps(sandbox, run_id)}
    assert steps[(f"{PHASE}-rev-1", "rollup")]["subject_sha"] == commits[3]["sha"]
    log = _run_log(sandbox, run_id)
    tips = [commits[2]["sha"][:12], commits[3]["sha"][:12]]
    assert _order(log, f"lane: the phase smoke at {tips[0]}", "lane: review round 1", f"lane: building {PHASE}-rev-1",
                  f"lane: {PHASE}-rev-1 rolled up", f"lane: the phase smoke at {tips[1]}", "lane: review round 2")
    # Once per phase: one phase reviewer call a round, none for a task.
    assert _reviews(sandbox, run_id) == ["phase/review/1", "phase/review/2"]
    by_task = {c["task"]: c["sha"] for c in commits}
    assert _approve_tasks(sandbox) == [[t, "approved", by_task[t]] for t in ("t1", "t2", "t3")]

    # Work comes back to the approved phase: t4. The chair reopens it, which ends the review episode; the next lane
    # builds t4 alone and reviews the phase afresh (round 4, after the boundary), never finishing on round 2's approve.
    sandbox.write(f"work/{INITIATIVE}/{PHASE}/t4.md", plan.work_item_text(
        {"id": "t4", "title": "Add note t4", "state": "ready", "phase": PHASE, "repo": "app"}, "Add notes/t4.txt."))
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    assert (_row(sandbox)["state"], _rounds(sandbox)[-1][:2]) == ("ready", (3, "reopened")), (tick.stdout, _rounds(sandbox))
    second = _answers({"t4": 1}, review=None)
    second[f"review_phase@{PHASE}-review-4"] = REJECT
    launchable.scripted(second)
    whole_before = _objects_since(sandbox, repo.origin, [])
    again = Worker(sandbox, env, "once", "--name", name).finished(timeout=300)

    row = _row(sandbox)
    reason = f"the phase review quarantined it in round 4: {REJECT['rationale']}"
    assert f"finished quarantined: {reason}" in again, again
    assert (row["state"], row["outcome"], row["claim_epoch"], row["reason"]) == ("finished", "quarantined", 2, reason), row
    assert [r[:2] for r in _rounds(sandbox)] == [(1, "revise"), (2, "approve"), (3, "reopened"), (4, "quarantine")]
    assert [s["task_id"] for s in _steps(sandbox, row["run_id"]) if s["kind"] == "build"] == ["t4"]
    assert _phase_steps(sandbox, row["run_id"]) == ["phase/smoke/4", "phase/review/4"]
    assert _reviews(sandbox, row["run_id"]) == ["phase/review/4"]
    # The second lane on this machine fetched only what origin gained since the first one's clone.
    warm = _clone_trace(sandbox, row["run_id"])
    assert (warm["mirror"], warm["how"], warm["received"]) == ("refreshed", "borrowed from the mirror", "0"), warm
    assert int(warm["fetched"]) == whole_before - held_before, (warm, whole_before, held_before)
    # The chair quarantines the open task with the round's reason, which triage reads; the approved ones stay.
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    tasks = _tasks(sandbox)
    assert [tasks[t][0] for t in ("t1", "t2", "t3", "t4")] == ["approved", "approved", "approved", "quarantined"], tasks
    assert tasks["t4"][2] == {"cause": "review", "reason": reason, "run": row["run_id"]}, tasks
    assert _row(sandbox)["state"] == "finished"  # not reopened while its task waited for the quarantine
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha


review_machine = review.review_machine  # the initiative review's machine, as a fixture of this module too

FIX_FAILED = ("UPDATE phase_queue SET state = 'finished', outcome = 'failed', attempts = 3, lease_until = '', "
              "reason = 'ran out' WHERE initiative = %s AND phase = 'fix'")
FIX_FINISHED = ("UPDATE phase_queue SET state = 'finished', outcome = 'approved', lease_until = '' "
                "WHERE initiative = %s AND phase = 'fix'")
RELEASED = "the rows it waited behind are finished: it is ready to review"


def test_the_chair_reopens_the_initiative_review_waiting_beside_a_ready_fix_and_releases_it_when_the_fix_finishes(
        review_machine):
    """The reopen rule on the real path: the review finished failed at the tip, the fix merged and moved the tip, then
    the operator re-grounded the fix (`cox worker reopen`) before the chair's next pass. That pass reopens the review
    through `review_changes` and the store's `reopen`: `waiting`, not `ready`, so no worker claims it beside the fix.
    Once the fix row is finished the next pass releases it."""
    sandbox, name, env, launchable, clone = review_machine
    launchable.scripted({**review._plan_answers(p1_review_1=APPROVE, p2_review_1=APPROVE, initiative_review_1=APPROVE,
                                                fix_review_1=APPROVE),
                         "build@fix": review._build("fix", "notes/fix.txt")})
    review._phases_built_and_merged(sandbox, env, name, clone)
    review._queued_review(sandbox)
    out = review._claim_once(sandbox, env, name)
    assert review._phase_row(sandbox, "initiative")["outcome"] == "failed", out
    review._lander(sandbox)
    fixed = review._fixed(sandbox, env, name, clone)

    assert _owner(sandbox, FIX_FAILED, args=(review.INITIATIVE,))[0] == 1
    reopened = sandbox.cox("worker", "reopen", f"{review.INITIATIVE}/fix", "--reason", "re-grounded", "--by", "smoke-op",
                           cwd=sandbox.workspace)
    assert reopened.returncode == 0, reopened.stdout + reopened.stderr
    assert review._phase_row(sandbox, "fix")["state"] == "ready"

    out = review._tick(sandbox)
    row = review._phase_row(sandbox, "initiative")
    assert (row["state"], row["outcome"]) == ("waiting", ""), (out, row)
    assert review._record(sandbox, review.INITIATIVE)["review_tip"]["tip"] == fixed

    out = review._tick(sandbox)  # the fix is still ready: the review stays waiting
    assert review._phase_row(sandbox, "initiative")["state"] == "waiting", out

    assert _owner(sandbox, FIX_FINISHED, args=(review.INITIATIVE,))[0] == 1
    out = review._tick(sandbox)
    row = review._phase_row(sandbox, "initiative")
    assert (row["state"], row["reason"]) == ("ready", RELEASED), (out, row)


def test_a_revision_of_a_file_only_the_phase_holds_is_built_on_the_phase_tip_with_the_lanes_own_clone(lane_machine):
    """E1, 2026-11-21: the lane rolls up in its own clone (E2) while its tasks build in the shared checkout, whose HEAD
    is main; a builder's scratch is cut at its runner's tree, which the lane left at that checkout, so the revision of
    a file the phase itself added did not apply there (`patch_outside_scratch`, three attempts). The scripted runner
    here builds in its tree (`runner.scripted.TREE`), as the Claude Code runner does: the revision deletes
    `lib/copy.py`, which only the phase tip holds, so it builds only on a tree at that tip."""
    sandbox, repo, name, env, _, launchable = lane_machine
    answers = _answers({"t1": 1, "t2": 1, "t3": 1}, review=None)
    _with_file(answers, "t1", "lib/helper.py", HELPER)
    _with_file(answers, "t2", "lib/copy.py", HELPER)
    answers[f"build@{PHASE}-rev-1"] = _build(DELETE_COPY, ["lib/copy.py"])
    answers[f"review_phase@{PHASE}-review-1"] = REVISE
    answers[f"review_phase@{PHASE}-review-2"] = APPROVE
    launchable.scripted({**answers, TREE: True})
    out = Worker(sandbox, env, "once", "--name", name).finished(timeout=420)

    row = _row(sandbox)
    run_id = row["run_id"]
    assert "finished approved: the phase review approved it in round 2" in out, (out, _run_log(sandbox, run_id))
    assert (row["state"], row["outcome"], row["attempts"]) == ("finished", "approved", 1), row
    assert _clone_trace(sandbox, run_id)["how"] == "borrowed from the mirror"  # the lane rolled up in its own clone
    assert "lib/copy.py" not in sandbox.git(repo.path, "ls-tree", "-r", "--name-only", "HEAD").split()  # main has none
    commits = _commits(sandbox, repo.origin)
    assert [(c["task"], c["kind"], c["run"]) for c in commits[3:]] == [(f"{PHASE}-rev-1", "revision", run_id)], commits
    assert sandbox.git(repo.origin, "log", "-1", "--format=%(trailers:key=Cox-Round,valueonly)", BRANCH).strip() == "1"
    files = sandbox.git(repo.origin, "ls-tree", "-r", "--name-only", BRANCH).split()
    assert "lib/helper.py" in files and "lib/copy.py" not in files, files
    assert [r[:2] + (r[3],) for r in _rounds(sandbox)] == [(1, "revise", f"{PHASE}-rev-1"), (2, "approve", "")]
    steps = {(s["task_id"], s["kind"]): s for s in _steps(sandbox, run_id)}
    assert steps[(f"{PHASE}-rev-1", "build")]["ok"] == 1 and steps[(f"{PHASE}-rev-1", "rollup")]["subject_sha"] == (
        commits[3]["sha"])
    # Every builder's tree is gone with the run: the shared checkout lists only itself.
    assert sandbox.git(repo.path, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_a_cap_round_that_asks_only_for_fat_approves_the_phase_and_records_the_fat(lane_machine):
    sandbox, repo, name, env, _, launchable = lane_machine
    answers = _answers({"t1": 1, "t2": 1, "t3": 1}, review=REVISE)  # rounds 1 and 2 revise on a correctness finding
    answers[f"review_phase@{PHASE}-review-3"] = ONLY_FAT
    for n in (1, 2):
        answers[f"build@{PHASE}-rev-{n}"] = _build(plan.new_file_patch(f"notes/rev-{n}.txt", f"rev {n}"), [f"notes/rev-{n}.txt"])
    launchable.scripted(answers)
    out = Worker(sandbox, env, "once", "--name", name).finished(timeout=420)

    row = _row(sandbox)
    assert "finished approved: the phase review approved it in round 3" in out, out
    assert (row["state"], row["outcome"], row["attempts"]) == ("finished", "approved", 1), row
    rounds = _rounds(sandbox)
    assert [r[:2] for r in rounds] == [(1, "revise"), (2, "revise"), (3, "approve")]
    assert rounds[2][2] == "revision budget spent, only fat left: fat A8: delete lib/copy.py (lib/copy.py)", rounds
    assert not [s for s in _steps(sandbox, row["run_id"]) if s["task_id"] == f"{PHASE}-rev-3"]  # no third revision
    intakes = sorted((sandbox.workspace / "intake").glob("*cleanup-after-phase*.md"))
    assert len(intakes) == 1, intakes
    text = intakes[0].read_text(encoding="utf-8")
    assert f"after: [{INITIATIVE}]" in text and "- fat in lib/copy.py: A8: delete lib/copy.py" in text, text
    assert f"Cleanup after phase {PHASE} of {INITIATIVE}" in text, text


def test_a_smoke_file_a_review_names_is_run_at_the_revisions_tip_and_its_check_is_the_smoke_row(lane_machine):
    """Round 1's rationale names `smoke/test_named.py`, a file the phase holds. Round 1's smoke ran only the level gate;
    round 2's smoke, at the revision's tip, also runs that file, whose check is in the `smoke` row the review reads."""
    sandbox, _, name, env, _, launchable = lane_machine
    answers = _answers({"t1": 1, "t2": 1, "t3": 1}, review=None)
    _with_file(answers, "t1", "lib/helper.py", HELPER)
    _with_file(answers, "t2", "lib/copy.py", HELPER)
    _with_file(answers, "t3", "smoke/test_named.py", "def test_named(): assert True")
    answers[f"build@{PHASE}-rev-1"] = _build(DELETE_COPY, ["lib/copy.py"])
    answers[f"review_phase@{PHASE}-review-1"] = {**REVISE, "rationale": "run smoke/test_named.py at the tip"}
    answers[f"review_phase@{PHASE}-review-2"] = APPROVE
    launchable.scripted(answers)
    out = Worker(sandbox, env, "once", "--name", name).finished(timeout=420)

    run_id = _row(sandbox)["run_id"]
    assert "finished approved: the phase review approved it in round 2" in out, (out, _run_log(sandbox, run_id))
    named = "python -m pytest smoke/test_named.py"
    cmds = {step: _owner(sandbox, "SELECT result_json->'cmds' FROM step_results WHERE run_id = %s AND step = %s",
                         args=(run_id, step))[0][0][0] for step in ("phase/smoke/1", "phase/smoke/2")}
    assert named not in cmds["phase/smoke/1"] and named in cmds["phase/smoke/2"], cmds
    ok, verdict, result = _owner(sandbox, "SELECT ok, verdict, result_json FROM step_results WHERE run_id = %s AND step = %s",
                                 args=(run_id, "phase/smoke/2"))[0][0]
    assert ok and verdict == "passed", (ok, verdict, result)
    assert [(c["name"], c["passed"]) for c in result["checks"]] == [("named-smoke", True)], result


def test_a_smoke_file_a_review_names_that_fails_reaches_the_next_review_as_a_failed_check(lane_machine):
    """Round 1's rationale names `smoke/test_named.py`, a file the phase holds that fails, and `smoke/test_gone.py`,
    which no tip holds. Round 2's smoke runs only the held file; its failure does not end the lane: the row records the
    failed check and review round 2 runs, reading it."""
    sandbox, _, name, env, _, launchable = lane_machine
    answers = _answers({"t1": 1, "t2": 1, "t3": 1}, review=None)
    _with_file(answers, "t1", "lib/helper.py", HELPER)
    _with_file(answers, "t2", "lib/copy.py", HELPER)
    _with_file(answers, "t3", "smoke/test_named.py", "def test_named(): assert False")
    answers[f"build@{PHASE}-rev-1"] = _build(DELETE_COPY, ["lib/copy.py"])
    answers[f"review_phase@{PHASE}-review-1"] = {**REVISE, "rationale": "run smoke/test_named.py and smoke/test_gone.py"}
    answers[f"review_phase@{PHASE}-review-2"] = APPROVE
    launchable.scripted(answers)
    out = Worker(sandbox, env, "once", "--name", name).finished(timeout=420)

    run_id = _row(sandbox)["run_id"]
    assert "finished approved: the phase review approved it in round 2" in out, (out, _run_log(sandbox, run_id))
    assert _phase_steps(sandbox, run_id) == ["phase/smoke/1", "phase/review/1", "phase/smoke/2", "phase/review/2"]
    ok, verdict, result = _owner(sandbox, "SELECT ok, verdict, result_json FROM step_results WHERE run_id = %s AND step = %s",
                                 args=(run_id, "phase/smoke/2"))[0][0]
    assert verdict == "failed", verdict
    assert ok and result["cmds"] == ["python -m pytest smoke/test_named.py"] and result["reusable"] is False, result
    assert [(c["name"], c["passed"]) for c in result["checks"]] == [("named-smoke", False)], result
    assert "assert False" in result["checks"][0]["output_tail"], result  # the tail the next review quotes


def test_reviewers_that_always_revise_stop_after_round_three_with_the_revision_budget_spent(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    answers = _answers({"t1": 1, "t2": 1, "t3": 1}, review=REVISE)  # every round: revise
    for n in (1, 2):
        answers[f"build@{PHASE}-rev-{n}"] = _build(plan.new_file_patch(f"notes/rev-{n}.txt", f"rev {n}"), [f"notes/rev-{n}.txt"])
    launchable.scripted(answers)
    out = Worker(sandbox, env, "once", "--name", name).finished(timeout=420)

    row = _row(sandbox)
    reason = f"the phase review quarantined it in round 3: revision budget spent: {REVISE['rationale']}"
    assert f"finished quarantined: {reason}" in out, out
    assert (row["state"], row["outcome"], row["attempts"], row["reason"]) == ("finished", "quarantined", 1, reason), row
    assert [r[:2] for r in _rounds(sandbox)] == [(1, "revise"), (2, "revise"), (3, "quarantine")]
    assert not list((sandbox.workspace / "intake").glob("*cleanup-after-phase*"))  # a correctness finding files no fat
    commits = _commits(sandbox, repo.origin)
    assert [(c["task"], c["kind"]) for c in commits[3:]] == [(f"{PHASE}-rev-1", "revision"), (f"{PHASE}-rev-2", "revision")]
    assert _phase_steps(sandbox, row["run_id"]) == [f"phase/{k}/{n}" for n in (1, 2, 3) for k in ("smoke", "review")]
    assert _reviews(sandbox, row["run_id"]) == [f"phase/review/{n}" for n in (1, 2, 3)]
    assert not [s for s in _steps(sandbox, row["run_id"]) if s["task_id"] == f"{PHASE}-rev-3"]  # no third revision
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    tasks = _tasks(sandbox)
    assert {t: v[0] for t, v in tasks.items()} == {"t1": "quarantined", "t2": "quarantined", "t3": "quarantined"}, tasks
    assert {v[2]["reason"] for v in tasks.values()} == {reason}
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha
