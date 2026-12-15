"""A phase_merge row can outlive its phase: one stranded before a removal finished the queue, or queued by a race with it.

Real `cox lander adopt --apply` and `cox lander once` against a real clone of a real bare origin and the store, with
the local forge. `ship` has p1 merged by adopt, p2 whose every task is dropped, and p3 built with a live task. Both
p2 and p3 have a queued phase_merge row when the pass runs:

- **The dead phase.** p2's row is finished `removed` with the reason, never claimed, and nothing is merged for it.
- **The live phase.** p3's row is performed as before: merged into `init/ship`, and its row is done.
"""

from __future__ import annotations

from pathlib import Path

from smoke import plan
from smoke.test_lander_lanes import _git, _item, _origin_git, _profile_with_cartridge, _record, _repository

REASON = "every task of the phase is dropped"


def _task_files(sandbox, *, p1: str, p3: str = "") -> None:
    sandbox.write("work/ship/initiative.md",
                  plan.work_item_text({"title": "ship", "repo": "~/src/app", "draft": "false"}, "An initiative."))
    sandbox.write("work/ship/p1/ship-t1.md", plan.work_item_text(
        {"id": "ship-t1", "title": "Phase one", "phase": "p1", "state": "approved", "merged_commit": p1}, "Task body"))
    sandbox.write("work/ship/p2/ship-t2.md", plan.work_item_text(
        {"id": "ship-t2", "title": "Phase two", "phase": "p2", "state": "dropped", "needs": "[ship-t1]"}, "Task body"))
    sandbox.write("work/ship/p3/ship-t3.md", plan.work_item_text(
        {"id": "ship-t3", "title": "Phase three", "phase": "p3", "state": "approved" if p3 else "ready", "needs": "[ship-t1]",
         **({"merged_commit": p3} if p3 else {})}, "Task body"))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr


def _commit_on(sandbox, repo: Path, branch: str, start: str, name: str) -> str:
    _git(sandbox, repo, "checkout", "--quiet", "-B", branch, start)
    (repo / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
    _git(sandbox, repo, "add", f"{name}.txt")
    _git(sandbox, repo, "commit", "--quiet", "-m", f"ship: {name}")
    _git(sandbox, repo, "checkout", "--quiet", "main")
    _git(sandbox, repo, "push", "--quiet", "origin", branch)
    return _git(sandbox, repo, "rev-parse", branch)


def _enqueue_merge(sandbox, phase: str) -> None:
    """A queued phase_merge row, through the store's own enqueue, as an event or a stranded queue leaves one."""
    sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import landing_store as ls; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        f"ls.enqueue(conn, ls.PHASE_MERGE, 'ship', phase={phase!r}, repo='', now=lander_ports.now_stamp(), reason='smoke'); "
        "print(json.dumps(None))")


def test_a_queued_merge_of_a_phase_whose_tasks_are_all_dropped_is_removed_and_a_live_phase_still_merges(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _task_files(sandbox, p1=_commit_on(sandbox, repo, "epic/ship/p1", "main", "p1"))
    adopted = sandbox.cox("lander", "adopt", "--apply", "ship")
    assert adopted.returncode == 0 and "phase p1 of ship merged into init/ship" in adopted.stdout, adopted.stdout + adopted.stderr
    _git(sandbox, repo, "fetch", "--quiet", "origin")
    p3 = _commit_on(sandbox, repo, "epic/ship/p3", "origin/init/ship", "p3")
    _task_files(sandbox, p1=_git(sandbox, repo, "rev-parse", "epic/ship/p1"), p3=p3)
    _enqueue_merge(sandbox, "p2")
    _enqueue_merge(sandbox, "p3")
    assert _item(sandbox, "phase_merge:ship:p2")["state"] == "queued"
    assert _item(sandbox, "phase_merge:ship:p3")["state"] == "queued"

    done = sandbox.cox("lander", "once")

    assert done.returncode == 0, done.stdout + done.stderr
    dead = _item(sandbox, "phase_merge:ship:p2")
    assert (dead["state"], dead["reason"], dead["attempts"], dead["claimed_by"]) == ("removed", REASON, 0, ""), dead
    assert f"phase_merge:ship:p2: removed: ship phase p2: {REASON}" in done.stdout, done.stdout
    assert "phase p2 of ship" not in done.stdout, "no merge was attempted for the dead phase"
    assert "merge_sha" not in (_record(sandbox, "ship").get("phases") or {}).get("p2", {})
    assert "phase p3 of ship merged into init/ship" in done.stdout, done.stdout
    assert _item(sandbox, "phase_merge:ship:p3")["state"] == "done"
    assert _origin_git(sandbox, origin, "merge-base", "--is-ancestor", p3, "refs/heads/init/ship").returncode == 0
