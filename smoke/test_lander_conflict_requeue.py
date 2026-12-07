"""A land that failed on a conflict is queued again by the pass after its initiative branch moves, and then lands.

Real `cox lander once` against a real clone of a real bare origin and the store. The row is seeded as the lander leaves
it after a conflict: failed, with the conflict error, on a conflicted record that kept the tip it saw. The branch really
conflicts with main until the operator merges it, so the record leaves `conflicted` by the trial merge alone.
"""
from __future__ import annotations

from smoke import plan
from smoke.test_lander_lanes import _git, _in_flight, _item, _profile_with_cartridge, _record, _repository

CONFLICT = "merging main into init/ship conflicted in README.md"

SEED = """
from pathlib import Path
from agent_tools import lander_ports
from harness import landing_store as ls

conn = lander_ports.connect(Path({runs!r}))
record = ls.get_record(conn, "ship")
ls.put_record(conn, {{**record, "state": "conflicted", "conflict_tip": {tip!r}}})
ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo=record["repo"], parent="main", now="2026-12-01T10:00:00Z")
ident = ls.item_id(ls.INITIATIVE_LAND, "ship")
assert ls.claim(conn, ident, "seed", now="2026-12-01T10:01:00Z", lease_until="2026-12-01T10:30:00Z")
assert ls.fail(conn, ident, "seed", now="2026-12-01T10:02:00Z", error={error!r})
print("null")
"""


def _integrate_task(sandbox, state: str) -> None:
    fields = {"id": "ship-t2", "title": "Integrate with main", "phase": "integrate", "state": state}
    sandbox.write("work/ship/integrate/ship-t2.md", plan.work_item_text(fields, "Resolve the conflicts"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr


def test_a_failed_conflict_land_is_requeued_once_its_branch_moves_and_then_lands(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, _origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")
    # README.md changes on main and on the initiative branch, so merging main into init/ship really conflicts.
    (repo / "README.md").write_text("main moved on\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "main: edit the readme")
    _git(sandbox, repo, "push", "--quiet", "origin", "main")
    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    (repo / "README.md").write_text("ship went its own way\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "ship: edit the readme")
    _git(sandbox, repo, "checkout", "--quiet", "main")
    tip = _git(sandbox, repo, "rev-parse", "init/ship")
    # What a send-back files: an integrate task not yet built, so the initiative is conflicted and not assembled.
    _integrate_task(sandbox, "ready")
    sandbox.python_json(SEED.format(runs=str(sandbox.workspace / "runs"), tip=tip, error=CONFLICT))
    ident = "initiative_land:ship"
    assert _item(sandbox, ident)["state"] == "failed"

    unmoved = sandbox.cox("lander", "once")
    assert unmoved.returncode == 0, unmoved.stdout + unmoved.stderr
    still = _item(sandbox, ident)
    assert (still["state"], still["attempts"], still["last_error"]) == ("failed", 1, CONFLICT), "its branch has not moved"
    assert (_record(sandbox, "ship")["state"], _record(sandbox, "ship")["conflict_tip"]) == ("conflicted", tip), "it still conflicts"

    # The operator merges main into the branch by hand, keeping the branch's readme, and pushes.
    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    _git(sandbox, repo, "merge", "--quiet", "--no-edit", "-s", "ours", "main")
    _git(sandbox, repo, "push", "--quiet", "origin", "init/ship")
    _git(sandbox, repo, "checkout", "--quiet", "main")
    pushed = _git(sandbox, repo, "rev-parse", "init/ship")
    assert pushed != tip

    moved = sandbox.cox("lander", "once")

    assert moved.returncode == 0, moved.stdout + moved.stderr
    assert "sweep: requeued ship to land" in moved.stdout + moved.stderr, moved.stdout + moved.stderr
    row = _item(sandbox, ident)
    assert (row["state"], row["attempts"]) == ("queued", 0), row
    assert _git(sandbox, repo, "rev-parse", "init/ship") == pushed, "the trial wrote no merge commit"
    assert "state: dropped" in (sandbox.workspace / "work/ship/integrate/ship-t2.md").read_text(encoding="utf-8")
    assert _record(sandbox, "ship")["state"] in ("assembled", "pr_open"), "nobody builds the integrate task: the pass drops it"

    landed = sandbox.cox("lander", "once")

    assert landed.returncode == 0, landed.stdout + landed.stderr
    assert "the pull request is open" in landed.stdout, landed.stdout + landed.stderr  # the pass before opened it
    assert _record(sandbox, "ship")["state"] == "pr_open"


def test_a_push_that_still_conflicts_costs_no_second_land_and_keeps_the_integrate_task(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, _origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")
    (repo / "README.md").write_text("main moved on\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "main: edit the readme")
    _git(sandbox, repo, "push", "--quiet", "origin", "main")
    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    (repo / "README.md").write_text("ship went its own way\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "ship: edit the readme")
    tip = _git(sandbox, repo, "rev-parse", "init/ship")
    _integrate_task(sandbox, "ready")
    sandbox.python_json(SEED.format(runs=str(sandbox.workspace / "runs"), tip=tip, error=CONFLICT))
    # A push that does not take main in: README.md still differs on both sides. The land is not retried, which is
    # what the `cox lander status` hint says: only a branch that merges its parent cleanly is queued again.
    (repo / "README.md").write_text("ship went its own way, again\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "ship: edit the readme again")
    _git(sandbox, repo, "push", "--quiet", "origin", "init/ship")
    pushed = _git(sandbox, repo, "rev-parse", "init/ship")
    _git(sandbox, repo, "checkout", "--quiet", "main")

    after = sandbox.cox("lander", "once")

    assert after.returncode == 0, after.stdout + after.stderr
    assert "requeued" not in after.stdout + after.stderr, after.stdout + after.stderr
    row = _item(sandbox, "initiative_land:ship")
    assert (row["state"], row["attempts"]) == ("failed", 1), row
    record = _record(sandbox, "ship")
    assert (record["state"], record["conflict_tip"]) == ("conflicted", pushed)
    assert "state: ready" in (sandbox.workspace / "work/ship/integrate/ship-t2.md").read_text(encoding="utf-8")
