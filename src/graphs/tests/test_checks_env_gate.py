"""`checks_env` gives a gate check the lane's gate share and any other check the task share; an operator's count wins."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_epic_driver import cart, repo  # noqa: F401 -- fixtures

from harness.epic_branches import checks_env
from harness.epic_build import run_level_checks
from harness.epic_context import Ctx
from harness.lane_workers import XDIST_VAR

PHASE = "p1"
PRINT = f'echo "workers=[${XDIST_VAR}]"'


@pytest.fixture(autouse=True)
def no_operator_count(monkeypatch) -> None:
    monkeypatch.delenv(XDIST_VAR, raising=False)


def _ctx(tmp_path: Path, repo_path: Path, cartridge: dict, **fields) -> Ctx:
    return Ctx(
        repo=repo_path, cartridge=cartridge, runner=None, specs={}, run_id="run-1", date="2026-12-02", max_parallel=1,
        ledger_path=tmp_path / "ledger.jsonl", provider_profile="p", runs_dir=tmp_path / "runs",
        worktree_root=tmp_path / "worktrees", assume=None, fix_attempts=0, initiative_id="init", default_ref="main", **fields,
    )


def test_a_gate_check_takes_the_gate_share_and_a_task_check_the_task_share(tmp_path) -> None:
    ctx = _ctx(tmp_path, tmp_path, {}, lane_workers=2, gate_workers=5)
    assert checks_env(ctx, {}, PHASE, "t1", gate=True)[XDIST_VAR] == "5"
    assert checks_env(ctx, {}, PHASE, "t1")[XDIST_VAR] == "2"


def test_a_gate_check_falls_back_to_the_task_share_when_the_lane_states_no_gate_share(tmp_path) -> None:
    ctx = _ctx(tmp_path, tmp_path, {}, lane_workers=2, gate_workers=None)
    assert checks_env(ctx, {}, PHASE, "t1", gate=True)[XDIST_VAR] == "2"


def test_no_share_at_all_adds_no_worker_count(tmp_path) -> None:
    ctx = _ctx(tmp_path, tmp_path, {})
    assert XDIST_VAR not in checks_env(ctx, {}, PHASE, "t1", gate=True)
    assert XDIST_VAR not in checks_env(ctx, {}, PHASE, "t1")


def test_an_operator_set_count_wins_for_a_gate_and_a_task_check(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(XDIST_VAR, "7")
    ctx = _ctx(tmp_path, tmp_path, {}, lane_workers=2, gate_workers=5)
    assert checks_env(ctx, {}, PHASE, "t1", gate=True)[XDIST_VAR] == "7"
    assert checks_env(ctx, {}, PHASE, "t1")[XDIST_VAR] == "7"


def test_the_level_check_is_spawned_with_the_gate_share_not_the_task_share(repo, tmp_path) -> None:  # noqa: F811
    cartridge = {"landing_areas": {"level_checks": [{"name": "level", "cmd": PRINT}]}}
    ctx = _ctx(tmp_path, repo, cartridge, lane_workers=2, gate_workers=5)
    ctx.phase_worktree(PHASE).mkdir(parents=True)
    record: dict = {}
    run_level_checks(ctx, PHASE, record)  # type: ignore[arg-type]
    (level,) = record["level_checks"]
    assert "workers=[5]" in level["output_tail"] and level["workers"] == "5"
