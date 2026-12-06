"""A land that failed on a conflict is queued again by the pass after its initiative branch moves.

Real `cox lander once` against a real clone of a real bare origin and the store. The row is seeded as the lander leaves
it after a conflict: failed, with the conflict error, on a conflicted record that kept the tip it saw.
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


def test_a_failed_conflict_land_is_requeued_with_no_attempts_once_its_branch_moves(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, _origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")
    tip = _git(sandbox, repo, "rev-parse", "init/ship")
    # What a send-back files: an integrate task not yet built, so the initiative is conflicted and not assembled.
    fields = {"id": "ship-t2", "title": "Integrate with main", "phase": "integrate", "state": "ready"}
    sandbox.write("work/ship/integrate/ship-t2.md", plan.work_item_text(fields, "Resolve the conflicts"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    sandbox.python_json(SEED.format(runs=str(sandbox.workspace / "runs"), tip=tip, error=CONFLICT))
    ident = "initiative_land:ship"
    assert _item(sandbox, ident)["state"] == "failed"

    unmoved = sandbox.cox("lander", "once")
    assert unmoved.returncode == 0, unmoved.stdout + unmoved.stderr
    still = _item(sandbox, ident)
    assert (still["state"], still["attempts"], still["last_error"]) == ("failed", 1, CONFLICT), "its branch has not moved"
    assert _record(sandbox, "ship")["conflict_tip"] == tip

    # The operator resolves the branch by hand and pushes.
    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    (repo / "resolved.txt").write_text("resolved by hand\n", encoding="utf-8")
    _git(sandbox, repo, "add", "resolved.txt")
    _git(sandbox, repo, "commit", "--quiet", "-m", "ship: resolve the conflict")
    _git(sandbox, repo, "push", "--quiet", "origin", "init/ship")
    _git(sandbox, repo, "checkout", "--quiet", "main")
    assert _git(sandbox, repo, "rev-parse", "init/ship") != tip

    moved = sandbox.cox("lander", "once")

    assert moved.returncode == 0, moved.stdout + moved.stderr
    assert "sweep: requeued ship to land" in moved.stdout + moved.stderr, moved.stdout + moved.stderr
    row = _item(sandbox, ident)
    assert (row["state"], row["attempts"]) == ("queued", 0), row
