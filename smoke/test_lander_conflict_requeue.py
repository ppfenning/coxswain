"""A land that failed on a conflict is queued again by the pass that sees its branch move, whether or not the push clears it.

Real `cox lander once` and `cox lander status` against a real clone of a real bare origin and the store. The record and
the land row are seeded as the lander leaves them after a conflict (`_send_back_initiative`, then the failed land): the
record `conflicted` by a `conflict` with the tip it was met at, its integrate task filed, the row failed with the
conflict error. README.md really differs on main and on the branch, so only the lander's one re-check of a conflicted
record (`recheck_conflicted`) decides when the conflict is gone; a push that does not clear it still requeues the land.
The resolution is pushed from the lander's own clone in the first case and from a second clone in the last conflict
case, where the lander's init/ship is stale. What is asserted is what those commands print and store.
"""
from __future__ import annotations

from smoke import plan
from smoke.test_lander_lanes import _git, _in_flight, _item, _profile_with_cartridge, _record, _repository

CONFLICT = "merging main into init/ship conflicted in README.md"
CHECKS = "gate checks failed on init/ship"
LAND = "initiative_land:ship"
RETRY = ("  merge its parent into the initiative branch and push it; once the branch has moved, the next "
         "lander pass (`cox lander once`) queues this land again")

SEED = """
from pathlib import Path
from agent_tools import lander_ports
from core import landing_record as lr
from harness import landing_store as ls

conn = lander_ports.connect(Path({runs!r}))
record = ls.get_record(conn, "ship")
sent = lr.with_state(record, "conflicted", "2026-12-01T10:02:00Z", error={error!r}, conflict_cause={cause!r})
ls.put_record(conn, {{**sent, "conflict_tip": {tip!r}}})
ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo=record["repo"], parent="main", now="2026-12-01T10:00:00Z")
ident = ls.item_id(ls.INITIATIVE_LAND, "ship")
assert ls.claim(conn, ident, "seed", now="2026-12-01T10:01:00Z", lease_until="2026-12-01T10:30:00Z")
assert ls.fail(conn, ident, "seed", now="2026-12-01T10:02:00Z", error={error!r})
print("null")
"""


def _task_state(sandbox) -> str:
    """The integrate task's state in the store."""
    return sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        "row = conn.query_one(\"SELECT state FROM work_items WHERE initiative = 'ship' AND task_id = 'ship-t2'\"); "
        "print(json.dumps(row[0]))")


def conflicted_land(sandbox, tmp_path, *, error: str = CONFLICT, cause: str = "conflict"):
    """`ship` in flight, its branch and main both editing README.md, sent back with an integrate task and its land
    failed with `error`. The clone (on main) and the branch tip the conflict was met at."""
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, _origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")
    (repo / "README.md").write_text("main moved on\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "main: edit the readme")
    _git(sandbox, repo, "push", "--quiet", "origin", "main")
    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    (repo / "README.md").write_text("ship went its own way\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "ship: edit the readme")
    _git(sandbox, repo, "push", "--quiet", "origin", "init/ship")
    _git(sandbox, repo, "checkout", "--quiet", "main")
    tip = _git(sandbox, repo, "rev-parse", "init/ship")
    fields = {"id": "ship-t2", "title": "Integrate with main", "phase": "integrate", "state": "ready"}
    sandbox.write("work/ship/integrate/ship-t2.md", plan.work_item_text(fields, "Resolve the conflicts"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    sandbox.python_json(SEED.format(runs=str(sandbox.workspace / "runs"), tip=tip, error=error, cause=cause))
    return repo, tip


def push_to_branch(sandbox, repo, *, readme: str | None = None, merge_main: bool = False) -> str:
    """Push init/ship: with main merged in keeping the branch's readme, or with another readme edit. Its new tip."""
    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    if merge_main:
        _git(sandbox, repo, "merge", "--quiet", "--no-edit", "-s", "ours", "main")
    if readme is not None:
        (repo / "README.md").write_text(readme, encoding="utf-8")
        _git(sandbox, repo, "commit", "--quiet", "-am", "ship: edit the readme again")
    _git(sandbox, repo, "push", "--quiet", "origin", "init/ship")
    _git(sandbox, repo, "checkout", "--quiet", "main")
    return _git(sandbox, repo, "rev-parse", "init/ship")


def lander(sandbox, *args: str) -> list[str]:
    done = sandbox.cox("lander", *args)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.splitlines()


def test_a_failed_conflict_land_is_requeued_once_its_branch_moves_and_then_lands(sandbox, tmp_path):
    repo, tip = conflicted_land(sandbox, tmp_path)

    assert lander(sandbox, "once") == ["lander: nothing to do"], "nothing moved: the conflict stands"
    status = lander(sandbox, "status")
    assert f"{LAND}: failed, waiting 0m, 1 attempt(s): {CONFLICT}" in status, status
    assert status[status.index(f"{LAND}: failed, waiting 0m, 1 attempt(s): {CONFLICT}") + 1] == RETRY, status
    assert status[:2] == ["ship: conflicted on init/ship -> main", "  phases: integrate open, p1 merged"], status

    pushed = push_to_branch(sandbox, repo, merge_main=True)
    assert pushed != tip

    moved = lander(sandbox, "once")

    # One re-check clears the record, the land it ended is queued again from nothing, and the land runs in the same pass.
    assert moved[:4] == [
        "ship: main now merges cleanly into init/ship; the conflict is cleared",
        "ship: dropped integrate task ship-t2",
        "sweep: requeued ship to land: main no longer conflicts with init/ship",
        "opened the pull request for ship: local forge: no pull request",
    ], moved
    row = _item(sandbox, LAND)
    assert (row["state"], row["attempts"], row["reason"]) == ("queued", 0, "sweep"), row
    assert CONFLICT not in row["last_error"], row
    assert _record(sandbox, "ship")["state"] == "pr_open"
    assert _task_state(sandbox) == "dropped"
    assert lander(sandbox, "status")[1] == "  phases: integrate merged, p1 merged"
    assert lander(sandbox, "once") == [
        f"{LAND}: waiting: the pull request is open and its merge waits for a person: local forge: no pull request"]
    assert _git(sandbox, repo, "rev-parse", "init/ship") == pushed, "the re-check wrote no merge commit"
    status = lander(sandbox, "status")
    assert "ship: pr_open on init/ship -> main  local forge: no pull request" in status, status
    assert "  phases: integrate merged, p1 merged" in status, status
    assert RETRY not in status, "a land no conflict failed shows no retry advice"


def test_a_push_that_still_conflicts_requeues_the_land_which_waits_on_its_record_and_keeps_the_integrate_task(sandbox, tmp_path):
    repo, _tip = conflicted_land(sandbox, tmp_path)
    # A push that does not take main in: README.md still differs on both sides. Any push requeues the land, as the goal
    # says, so a re-check that cannot probe the merge never leaves the row failed for good.
    pushed = push_to_branch(sandbox, repo, readme="ship went its own way, again\n")

    assert lander(sandbox, "once") == [
        "sweep: requeued ship to land: init/ship moved since its conflict",
        f"{LAND}: waiting: ship is conflicted, not assembled",
    ]

    row = _item(sandbox, LAND)
    assert (row["state"], row["attempts"], row["reason"]) == ("queued", 0, "sweep"), row
    record = _record(sandbox, "ship")
    assert (record["state"], record["conflict_cause"], record["error"]) == ("conflicted", "conflict", CONFLICT), record
    assert _task_state(sandbox) == "ready"
    assert _git(sandbox, repo, "rev-parse", "init/ship") == pushed
    status = lander(sandbox, "status")
    assert "ship: conflicted on init/ship -> main" in status, status


def test_a_land_its_gate_checks_failed_is_not_requeued_and_shows_no_conflict_advice(sandbox, tmp_path):
    repo, _tip = conflicted_land(sandbox, tmp_path, error=CHECKS, cause="checks")
    push_to_branch(sandbox, repo, merge_main=True)  # main merges cleanly now: a checks send-back is not cleared by it

    assert lander(sandbox, "once") == ["lander: nothing to do"]

    row = _item(sandbox, LAND)
    assert (row["state"], row["attempts"], row["last_error"]) == ("failed", 1, CHECKS), row
    assert (_record(sandbox, "ship")["state"], _task_state(sandbox)) == ("conflicted", "ready")
    status = lander(sandbox, "status")
    assert f"{LAND}: failed, waiting 0m, 1 attempt(s): {CHECKS}" in status, status
    assert RETRY not in status, status


def test_a_resolution_pushed_from_another_clone_is_seen_by_one_pass_which_clears_requeues_and_opens_the_pr(sandbox, tmp_path):
    repo, tip = conflicted_land(sandbox, tmp_path)
    # Another machine's clone resolves the conflict and pushes; the lander's clone keeps the old tip, so the pass must
    # judge the tip origin holds (2026-12-06).
    other = tmp_path / "other"
    _git(sandbox, tmp_path, "clone", "--quiet", str(tmp_path / "app.git"), str(other))
    _git(sandbox, other, "checkout", "--quiet", "init/ship")
    _git(sandbox, other, "merge", "--quiet", "--no-edit", "-s", "ours", "origin/main")
    _git(sandbox, other, "push", "--quiet", "origin", "init/ship")
    pushed = _git(sandbox, other, "rev-parse", "init/ship")
    assert _git(sandbox, repo, "rev-parse", "refs/heads/init/ship") == tip != pushed, "the lander's branch is stale"

    moved = lander(sandbox, "once")

    assert moved[:4] == [
        "ship: main now merges cleanly into init/ship; the conflict is cleared",
        "ship: dropped integrate task ship-t2",
        "sweep: requeued ship to land: main no longer conflicts with init/ship",
        "opened the pull request for ship: local forge: no pull request",
    ], moved
    row = _item(sandbox, LAND)
    assert (row["state"], row["attempts"], row["reason"]) == ("queued", 0, "sweep"), row
    assert (_record(sandbox, "ship")["state"], _task_state(sandbox)) == ("pr_open", "dropped")
    assert _git(sandbox, repo, "rev-parse", "refs/heads/init/ship") == pushed, "the lander's branch was brought forward"
    status = lander(sandbox, "status")
    assert status[:2] == ["ship: pr_open on init/ship -> main  local forge: no pull request",
                          "  phases: integrate merged, p1 merged"], status
    assert RETRY not in status, status
