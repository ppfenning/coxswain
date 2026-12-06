"""A landing record stuck `conflicted` is cleared by the next real `cox lander once` pass once main merges into the
initiative branch cleanly.

2026-12-06: five initiatives sat `conflicted` after their conflict was gone, one of them merged by hand with no
conflict at all. Real `cox lander once` against a real clone of a real bare origin and the store: the record is written
as the lander writes it when a land conflicts, the initiative branch and main then touch different files, and one pass
moves the record out of `conflicted`. A branch whose merge still conflicts stays `conflicted` through the same pass.
"""

from __future__ import annotations

from smoke import plan
from smoke.test_lander_lanes import _git, _profile_with_cartridge, _record, _repository

CLEARED = "now merges cleanly into init/ship; the conflict is cleared"


def _conflicted_record(sandbox, tmp_path) -> None:
    done = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from core import landing_record as lr; "
        "from harness import landing_store as ls; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); now = '2026-01-01T00:00:00Z'; "
        "record = lr.new_record('ship', repo='app', branch='init/ship', parent='main', base_sha='0' * 40, now=now); "
        "ls.put_record(conn, lr.with_state(record, 'conflicted', now, error='the parent conflicts')); "
        "print(json.dumps(ls.get_record(conn, 'ship')['state']))")
    assert done == "conflicted", done


def _queue_the_integrate_row(sandbox) -> None:
    """The row the lander filed with the integrate task, written through the store's own phase-queue writer."""
    done = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import store_phases; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        "store_phases.apply_changes(conn, [{'op': 'insert', 'initiative': 'ship', 'phase': 'integrate', 'repo': 'app'}], 'smoke'); "
        "print(json.dumps('queued'))")
    assert done == "queued", done


def _integrate_state(sandbox) -> tuple[str, str]:
    """(the integrate task's state, the integrate row's state) in the store."""
    out = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        "task = conn.query_one(\"SELECT state FROM work_items WHERE initiative = 'ship' AND task_id = 'ti'\"); "
        "row = conn.query_one(\"SELECT state FROM phase_queue WHERE initiative = 'ship' AND phase = 'integrate'\"); "
        "print(json.dumps([task[0], row[0]]))")
    return out[0], out[1]


def _commit_file(sandbox, repo, branch: str, name: str, text: str) -> None:
    _git(sandbox, repo, "checkout", "--quiet", branch)
    (repo / name).write_text(text, encoding="utf-8")
    _git(sandbox, repo, "add", name)
    _git(sandbox, repo, "commit", "--quiet", "-m", f"{branch}: {name}")
    _git(sandbox, repo, "push", "--quiet", "origin", branch)


def _pass(sandbox, tmp_path, *, main_file: str) -> str:
    _profile_with_cartridge(sandbox, tmp_path, gate="full")
    repo, _ = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _git(sandbox, repo, "branch", "init/ship", "main")
    _commit_file(sandbox, repo, "init/ship", "shared.txt", "initiative\n")
    _commit_file(sandbox, repo, "main", main_file, "main\n")
    sandbox.write("work/ship/initiative.md",
                  plan.work_item_text({"title": "ship", "repo": "~/src/app", "draft": "false"}, "An initiative."))
    sandbox.write("work/ship/integrate/ti.md", plan.work_item_text(
        {"id": "ti", "title": "Integrate", "phase": "integrate", "state": "ready"}, "Resolve."))
    imported = sandbox.cox("route", "import")
    assert imported.returncode == 0, imported.stdout + imported.stderr
    _queue_the_integrate_row(sandbox)
    _conflicted_record(sandbox, tmp_path)
    done = sandbox.cox("lander", "once")
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_a_conflicted_record_whose_parent_now_merges_cleanly_leaves_conflicted_in_one_lander_pass(sandbox, tmp_path):
    out = _pass(sandbox, tmp_path, main_file="elsewhere.txt")
    assert CLEARED in out, out
    assert _record(sandbox, "ship")["state"] == "building", _record(sandbox, "ship")
    assert _integrate_state(sandbox) == ("dropped", "finished"), _integrate_state(sandbox)


def test_a_conflicted_record_whose_parent_still_conflicts_stays_conflicted_through_a_lander_pass(sandbox, tmp_path):
    out = _pass(sandbox, tmp_path, main_file="shared.txt")
    assert CLEARED not in out, out
    assert _record(sandbox, "ship")["state"] == "conflicted", _record(sandbox, "ship")
    assert _integrate_state(sandbox) == ("ready", "ready"), _integrate_state(sandbox)
