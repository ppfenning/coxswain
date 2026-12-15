"""The launch worker's pass leaves its why-not-launched reasons beside the runs, as the full tick does.

The pass is the real loop (`chair_queue.run`) over the real launch plan (`chair_plan.plan_kind`) and the real chore
(`chair_worker_chores.launch_chores`); only the loop's ports are plain lambdas, as in `test_chair_worker_chores`.
"""

from __future__ import annotations

import json

from agent_tools import chair_queue, chair_worker_chores, mcp_ports
from tests.test_chair_launch_stall import _IDS, _symptom
from tests.test_chair_queue_alarms import KINDS, _facts
from tests.test_chair_worker_chores import Rig, _pass, _ports


def _facts_with(launch_cap: int) -> dict:
    """The launch plan of eleven ready initiatives under `launch_cap`, with no tick holding the chair lease."""
    return {**_symptom(launch_cap=launch_cap), **{k: v for k, v in _facts(frozenset(KINDS)).items() if k in _QUEUE_KEYS}}


_QUEUE_KEYS = ("lease", "chair_queues", "queue_leases", "queue_lease_now")


def _written(runs_dir) -> dict:
    return json.loads((runs_dir / mcp_ports.UNLAUNCHED_FILE).read_text(encoding="utf-8"))


def test_a_launch_pass_that_plans_unlaunched_actions_writes_each_initiative_and_its_reason(tmp_path):
    chores = chair_worker_chores.launch_chores(Rig(tmp_path).deps())
    _pass("launch", _facts_with(0), chores)  # type: ignore[arg-type]
    reasons = {r["initiative"]: r["reason"] for r in _written(tmp_path)["reasons"]}
    assert set(reasons) == set(_IDS)
    assert all(reasons.values())


def test_the_next_pass_replaces_the_file_and_a_pass_with_no_unlaunched_action_leaves_no_reasons(tmp_path):
    chores = chair_worker_chores.launch_chores(Rig(tmp_path).deps())
    _pass("launch", _facts_with(0), chores)  # type: ignore[arg-type]
    assert _written(tmp_path)["reasons"]
    _pass("launch", {**_facts_with(0), "initiatives": []}, chores)  # type: ignore[arg-type]
    assert _written(tmp_path)["reasons"] == []


def test_a_dry_run_pass_leaves_the_file_as_it_was(tmp_path):
    chores = chair_worker_chores.launch_chores(Rig(tmp_path).deps())
    path = tmp_path / mcp_ports.UNLAUNCHED_FILE
    path.write_text("as it was\n", encoding="utf-8")
    lines: list = []
    ports = _ports(_facts_with(0), chores, [], [], lines)  # type: ignore[arg-type]
    assert chair_queue.run("launch", ports, chair_queue.Timing(poll=60, settle=0), once=True, dry_run=True) == 0
    assert path.read_text(encoding="utf-8") == "as it was\n"


def test_a_failed_write_leaves_the_pass_and_the_file_as_they_were(tmp_path):
    deps = Rig(tmp_path).deps()
    path = tmp_path / mcp_ports.UNLAUNCHED_FILE
    path.mkdir()  # a directory in the file's place: the write must fail
    chores = chair_worker_chores.launch_chores(deps)
    _, _, lines = _pass("launch", _facts_with(0), chores)  # type: ignore[arg-type]
    assert path.is_dir()
    assert "chores failed" not in lines[-1]
