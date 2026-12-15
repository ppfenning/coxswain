"""A need on a dropped task no longer blocks a task-model initiative, and the chair hears of it once, against a real store.

Initiative `a` is filed with one task, which is then dropped. Initiative `b`'s ready task needs it. The first pass of
`cox chair worker --kind launch --once` launches `b` and records one `needs_chair` row, cause `need_dropped`, naming the
dropped task. A second pass raises no second row: the recorded action keeps the `need` field the dedupe key reads, and
the row stays inside the chair's action window.
"""

from __future__ import annotations

import pytest

from smoke import plan
from smoke.conftest import decompose_ready
from smoke.test_chair_launch_queue import _actions, _launch_pass, _profile, _queue

psycopg = pytest.importorskip("psycopg")

DROPPED = """import json
from harness import store_api
print(json.dumps(type(store_api.set_work_state({url!r}, "a", "a-t1", "dropped", "smoke", "2026-12-02T00:00:00Z",
                                              phase="p1")).__name__))
"""


def _file(sandbox, name: str, **task: str) -> None:
    sandbox.write(f"intake/done/{name}.md", plan.work_item_text({"title": name.upper(), "repo": "app"}, name))
    fields = {"id": name, "title": name.upper(), "repo": "~/src/app", "intake": f"intake/{name}.md"}
    sandbox.write(f"work/{name}/initiative.md", plan.work_item_text(fields, f"Ship {name}."))
    item = {"id": f"{name}-t1", "title": f"{name} t1", "state": "ready", "phase": "p1", "repo": "app", **task}
    sandbox.write(f"work/{name}/p1/{name}-t1.md", plan.work_item_text(item, f"Add {name}."))


def test_a_task_whose_only_need_is_dropped_is_launched_and_the_dropped_need_is_reported_once(logged_in_launchable):
    launchable = logged_in_launchable
    sandbox = launchable.sandbox
    decompose_ready(launchable)  # one free lane, which is what launches `b`
    _queue(_profile(sandbox), "launch")
    _file(sandbox, "a")
    _file(sandbox, "b", needs="[a-t1]")
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr
    assert sandbox.python_json(DROPPED.format(url=sandbox.store_url)) == "StateSet"

    first = _launch_pass(sandbox)
    launched = [r for r in _actions(sandbox.store_url, "launch_epic") if r[0] == "done" and '"initiative": "b"' in r[1]]
    assert launched, first.stdout + first.stderr
    second = _launch_pass(sandbox)

    raised = [r for r in _actions(sandbox.store_url, "needs_chair") if "need_dropped" in r[1]]
    why = f"{first.stdout}\n{second.stdout}\n{raised}"
    assert len(raised) == 1 and '"need": "a-t1"' in raised[0][1] and '"initiative": "b"' in raised[0][1], why
