"""Every epic check call site spawns its command with the worker count: a really spawned command prints what its environment holds."""

from __future__ import annotations

import os
import sys
from dataclasses import replace

import pytest
from test_epic_driver import (  # noqa: F401 -- cart and repo are fixtures
    _DELETE_BENCH_TXT,
    _TRIM_PHASE,
    Runner,
    _trim_patches,
    _with_style,
    cart,
    drive,
    initiative,
    new_file_patch,
    repo,
)

from harness.epic_branches import _merge_checks
from harness.lane_workers import LANE_CAPACITY_VAR, XDIST_VAR, lane_workers_from
from harness.resume import load_result
from tests.test_epic_rescue import PHASE, TASK, _rescue, _setup

PRINT = f'echo "workers=[${XDIST_VAR}]"'

# 3 parallel tasks (`drive`'s default) on 20 cores: a stated capacity of 2 gives a task check 20 // 6 = 3 workers and a
# check that runs alone 20 // 2 = 10; with none stated a task check gets 20 // 3 = 6, and so does a gate check.
BOTH = pytest.mark.parametrize(
    ("capacity", "workers", "gate"),
    [("2", "3", "10"), (None, "6", "6")],
    ids=["capacity-2-with-3-parallel-on-20-cores", "no-capacity-3-parallel-on-20-cores"],
)


@pytest.fixture(autouse=True)
def twenty_cores(monkeypatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 20)  # the machine's core count, not one of the code's own seams
    monkeypatch.delenv(LANE_CAPACITY_VAR, raising=False)
    monkeypatch.delenv(XDIST_VAR, raising=False)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)  # a lane started by an older harness exports its own --basetemp


def _stated(monkeypatch, capacity: str | None) -> None:
    if capacity is not None:
        monkeypatch.setenv(LANE_CAPACITY_VAR, capacity)


def _states_workers(result: dict, workers: str) -> None:
    """The count a result carries as a field, absent when the child environment stated none."""
    assert (result.get("workers") == workers) if workers else ("workers" not in result)


def _work() -> dict:
    work = initiative(two_phases=False)
    next(i for i in work["items"] if i["id"] == "t1-probe")["verify"] = [PRINT]
    return work


@BOTH
def test_every_check_prints_the_cap_it_was_spawned_with(repo, cart, tmp_path, monkeypatch, capacity, workers, gate) -> None:  # noqa: F811
    _stated(monkeypatch, capacity)
    fixed = tmp_path / "lint-fix.out"
    cart["landing_areas"]["checks"] = [{"name": "probe", "cmd": PRINT, "fix": f'echo "[${XDIST_VAR}]" > {fixed}'}]
    cart["landing_areas"]["level_checks"] = [{"name": "level", "cmd": PRINT}]
    result, _ = drive(repo, cart, tmp_path, work=_work())

    printed = f"workers=[{workers}]"
    for task in result["tasks"]:
        (check,) = task["change_facts"]["checks"]
        assert printed in check["output_tail"]
        _states_workers(check, workers)
    evidence = {row["check"]: row["output"] for t in result["tasks"] for row in t["evidence"]}
    assert f"workers: {workers}" in evidence["checks:probe"]
    assert printed in evidence["verify:1"]
    assert f"workers: {workers}" in evidence["verify:1"]

    (level,) = result["phases"][0]["level_checks"]
    assert f"workers=[{gate}]" in level["output_tail"]
    _states_workers(level, gate)
    assert fixed.read_text().strip() == f"[{workers}]"


@BOTH
def test_the_coverage_floor_carries_the_cap(repo, cart, tmp_path, monkeypatch, capacity, workers, gate) -> None:  # noqa: F811
    """The floor's checks run in a scratch worktree named `after`, and nothing captures their output but a file."""
    _stated(monkeypatch, capacity)
    seen = tmp_path / "seen.log"
    cmd = f'echo "$(pwd -P) [${XDIST_VAR}]" >> {seen}; {sys.executable} check.py'
    cart["landing_areas"]["checks"] = [{"name": "lint", "cmd": cmd}]
    runner = Runner(_trim_patches(), style={_TRIM_PHASE: _DELETE_BENCH_TXT})
    result, _ = drive(repo, _with_style(cart), tmp_path, runner=runner, work=initiative(two_phases=False))

    assert result["phases"][0]["trim"] == "trim: 1 lines removed"
    floor = [line for line in seen.read_text().splitlines() if line.split()[0].endswith("/after")]
    assert floor and all(line.endswith(f"[{workers}]") for line in floor)


@BOTH
def test_the_merge_checks_carry_the_cap(repo, cart, tmp_path, monkeypatch, capacity, workers, gate) -> None:  # noqa: F811
    """The merged tree's level checks are spawned as a task check is, with the task share."""
    _stated(monkeypatch, capacity)
    seen = tmp_path / "merge-seen.out"
    cart["landing_areas"]["level_checks"] = [{"name": "level", "cmd": f'echo "[${XDIST_VAR}]" > {seen}'}]
    ctx, _, _ = _setup(repo, cart, tmp_path, new_file_patch("t1-probe.txt"))
    ctx = replace(ctx, lane_workers=lane_workers_from(os.environ, os.cpu_count() or 1, 3), gate_workers=lane_workers_from(os.environ, os.cpu_count() or 1))

    merge = _merge_checks(ctx, PHASE)
    assert merge is not None
    assert merge(tmp_path)[0] is True
    assert seen.read_text().strip() == f"[{workers}]"


@BOTH
def test_the_rescue_checks_carry_the_cap(repo, cart, tmp_path, monkeypatch, capacity, workers, gate) -> None:  # noqa: F811
    _stated(monkeypatch, capacity)
    cart["landing_areas"]["checks"] = [{"name": "probe", "cmd": PRINT}]
    ctx, item, _ = _setup(repo, cart, tmp_path, new_file_patch("t1-probe.txt"))
    # `rescue_task` skips `drive`, so derive the field as `run_epic` does, for 3 parallel tasks.
    ctx = replace(ctx, lane_workers=lane_workers_from(os.environ, os.cpu_count() or 1, 3))

    assert _rescue(ctx, item, Runner({}))["status"] == "approved"
    (row,) = load_result(ctx.runs_dir, "rescue-1", PHASE, TASK)["evidence"]
    assert row["source"] == "harness_verify" and f"workers=[{workers}]" in row["output"]
