"""A phase whose task needs a task of another open initiative is not queued until that task is done.

Two initiatives are filed through the installed `cox route store-fill`. The second's only task needs the first's.
`cox chair worker --kind launch --once` (the `queue_phases` step, which reads the store through `gather_facts` and
`launchable_phases`) queues the first and leaves the second out. Once the first's task is done in the store, the next
pass queues the second. A first task that is dropped never adds its code, so the second stays unqueued.
"""

from __future__ import annotations

import pytest

from smoke import plan
from smoke.test_chair_launch_queue import _cartridge, _launch_pass, _profile, _queue, _queued_rows

psycopg = pytest.importorskip("psycopg")

DONE = """import json
from harness import store_api
print(json.dumps(type(store_api.set_work_state({url!r}, "a", "a-t1", "done", "smoke", "2026-12-02T00:00:00Z",
                                              phase="p1")).__name__))
"""
DROPPED = DONE.replace('"done"', '"dropped"')


def _file(sandbox, name: str, **task: str) -> None:
    sandbox.write(f"intake/done/{name}.md", plan.work_item_text({"title": name.upper(), "repo": "app"}, name))
    fields = {"id": name, "title": name.upper(), "repo": "~/src/app", "intake": f"intake/{name}.md"}
    sandbox.write(f"work/{name}/initiative.md", plan.work_item_text(fields, f"Ship {name}."))
    item = {"id": f"{name}-t1", "title": f"{name} t1", "state": "ready", "phase": "p1", "repo": "app", **task}
    sandbox.write(f"work/{name}/p1/{name}-t1.md", plan.work_item_text(item, f"Add {name}."))


def test_a_phase_with_a_need_on_another_initiative_waits_until_that_task_is_done(launchable):
    sandbox = launchable.sandbox
    _cartridge(launchable, lane_model="phase", lane_prereqs=False)
    _queue(_profile(sandbox), "launch")
    _file(sandbox, "a")
    _file(sandbox, "b", needs="[a-t1]")
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr

    first = _launch_pass(sandbox)
    assert [r[0] for r in _queued_rows(sandbox.store_url)] == ["a"], first.stdout + first.stderr

    assert sandbox.python_json(DONE.format(url=sandbox.store_url)) == "StateSet"
    second = _launch_pass(sandbox)
    assert sorted(r[0] for r in _queued_rows(sandbox.store_url)) == ["a", "b"], second.stdout + second.stderr


def test_a_phase_with_a_need_on_a_dropped_task_of_another_initiative_stays_unqueued(launchable):
    sandbox = launchable.sandbox
    _cartridge(launchable, lane_model="phase", lane_prereqs=False)
    _queue(_profile(sandbox), "launch")
    _file(sandbox, "a")
    _file(sandbox, "b", needs="[a-t1]")
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr

    first = _launch_pass(sandbox)
    assert [r[0] for r in _queued_rows(sandbox.store_url)] == ["a"], first.stdout + first.stderr

    assert sandbox.python_json(DROPPED.format(url=sandbox.store_url)) == "StateSet"
    for _ in range(2):
        later = _launch_pass(sandbox)
        assert "b" not in [r[0] for r in _queued_rows(sandbox.store_url)], later.stdout + later.stderr
