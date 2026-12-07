"""A conflicted record whose branch now merges its parent reads assembled on the next pass, and its land opens the PR.

Real `cox lander once` against a real clone of a real bare origin and the store. The record is seeded as the send-back
leaves it: conflicted, its integrate entry conflicted too, and a failed land row. The operator then merges main into
the initiative branch and pushes; the next pass re-derives the record from a trial merge and the pass after lands it.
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
phases = {{**(record.get("phases") or {{}}), "integrate": {{"state": "conflicted"}}}}
ls.put_record(conn, {{**record, "state": "conflicted", "conflict_tip": {tip!r}, "phases": phases}})
ls.enqueue(conn, ls.INITIATIVE_LAND, "ship", repo=record["repo"], parent="main", now="2026-12-01T10:00:00Z")
ident = ls.item_id(ls.INITIATIVE_LAND, "ship")
assert ls.claim(conn, ident, "seed", now="2026-12-01T10:01:00Z", lease_until="2026-12-01T10:30:00Z")
assert ls.fail(conn, ident, "seed", now="2026-12-01T10:02:00Z", error={error!r})
print("null")
"""


def test_a_conflicted_record_reads_assembled_once_its_branch_merges_the_parent_and_its_land_opens_the_pr(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, _origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")
    (repo / "README.md").write_text("main moved on\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "main: edit the readme")
    _git(sandbox, repo, "push", "--quiet", "origin", "main")
    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    (repo / "README.md").write_text("ship went its own way\n", encoding="utf-8")
    _git(sandbox, repo, "commit", "--quiet", "-am", "ship: edit the readme")
    _git(sandbox, repo, "checkout", "--quiet", "main")
    tip = _git(sandbox, repo, "rev-parse", "init/ship")
    fields = {"id": "ship-t2", "title": "Integrate with main", "phase": "integrate", "state": "ready"}
    sandbox.write("work/ship/integrate/ship-t2.md", plan.work_item_text(fields, "Resolve the conflicts"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    sandbox.python_json(SEED.format(runs=str(sandbox.workspace / "runs"), tip=tip, error=CONFLICT))

    still = sandbox.cox("lander", "once")
    assert still.returncode == 0, still.stdout + still.stderr
    assert _record(sandbox, "ship")["state"] == "conflicted", "the branch still conflicts with main"
    assert "still conflicts with main in README.md" in still.stdout + still.stderr, still.stdout + still.stderr

    _git(sandbox, repo, "checkout", "--quiet", "init/ship")
    _git(sandbox, repo, "merge", "--quiet", "--no-edit", "-s", "ours", "main")
    _git(sandbox, repo, "push", "--quiet", "origin", "init/ship")
    _git(sandbox, repo, "checkout", "--quiet", "main")

    moved = sandbox.cox("lander", "once")

    assert moved.returncode == 0, moved.stdout + moved.stderr
    record = _record(sandbox, "ship")
    assert record["state"] in ("assembled", "pr_open"), record
    assert record["phases"]["integrate"]["state"] == "merged", record
    assert "state: dropped" in (sandbox.workspace / "work/ship/integrate/ship-t2.md").read_text(encoding="utf-8")

    landed = sandbox.cox("lander", "once")

    assert landed.returncode == 0, landed.stdout + landed.stderr
    assert _record(sandbox, "ship")["state"] == "pr_open"
    assert _item(sandbox, "initiative_land:ship")["state"] in ("done", "queued", "claimed"), "the land is no longer failed"
