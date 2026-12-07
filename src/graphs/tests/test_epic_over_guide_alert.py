"""A call that finished past its guide reaches the operator as a needs-you note and is never quarantined for cost."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

import harness.epic as epic
from harness.epic_run import over_guide_notes
from harness.store_migrate import open_store
from runner.claude_code_runner import ClaudeCodeRunner
from tests.test_epic_store_done import INITIATIVE, _ctx, _repo

OVER = {"id": "c1", "role": "build", "task_id": "t1-probe", "cost_usd": 1.5, "ceiling_usd": 0.6, "over_guide": True}
WITHIN = {"id": "c2", "role": "plan", "task_id": "t2-next", "cost_usd": 0.2, "ceiling_usd": 0.6}

PROFILE = {
    "profile": "fake-claude-code",
    "runner": "claude-code",
    "tiers": {"cheap": "haiku", "standard": "sonnet", "deep": "opus"},
    "tools": {"build": ["Read", "Grep", "Glob"]},
    "role_budget_usd": {"plan": 0.6},
}

OVER_GUIDE_REPLY = (
    '{"type": "result", "is_error": false, "structured_output": {"ok": true}, "total_cost_usd": 1.5, "num_turns": 9}'
)


def test_an_over_guide_row_gives_one_note_carrying_the_cost_and_the_guide() -> None:
    [(call_id, ref, note)] = over_guide_notes([OVER, WITHIN, OVER], told=())
    assert (call_id, ref) == ("c1", "coxswain://task/t1-probe")
    assert "node 'build' cost $1.50 of guide $0.60" in note


def test_a_call_already_told_gives_no_second_note() -> None:
    assert over_guide_notes([OVER], told={"c1"}) == []


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.real_courier
def test_a_call_made_after_the_last_fold_is_told_to_the_operator_and_nothing_is_quarantined(
    tmp_path, monkeypatch
) -> None:
    store_conn = open_store("sqlite:///:memory:", "2026-12-06T00:00:00Z")
    log = tmp_path / "cox.log"
    log.write_text("", encoding="utf-8")
    _executable(tmp_path / "bin" / "cox", '#!/bin/sh\necho "$@" >> "$COX_LOG"\n')
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("COX_LOG", str(log))
    claude = _executable(tmp_path / "claude", f"#!/bin/sh\ncat > /dev/null\ncat <<'EOF'\n{OVER_GUIDE_REPLY}\nEOF\n")
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(claude), cwd=tmp_path)
    ctx = _ctx(store_conn, _repo(tmp_path), runner=runner, max_parallel=1, land_at=epic.DEFAULT_LAND_AT)
    items = [{"id": "a1", "phase": "p1", "state": "ready", "needs": [], "body": "b"}]
    phases: list = []
    quarantined: list = []

    def phase_without_calls(_ctx, *, initiative, phase, parents, items, only):
        return {
            "phase": phase, "status": "complete", "parents": [], "awaiting_tasks": [],
            "task_records": [], "quarantined": [], "batch": [],
        }  # fmt: skip

    def add_phase(record):
        """Recording a phase runs after its fold, so the call made here is one no fold follows."""
        runner.run(role="plan", schema={"type": "object"}, prompt="go", task="t1-probe")
        phases.append(record)
        epic.record_phase(ctx, record)

    monkeypatch.setattr(epic, "run_phase_tasks", phase_without_calls)
    epic._run_lanes(
        ctx, initiative={"id": INITIATIVE}, items=items, parents={"p1": set()}, waves=[["p1"]],
        add_phase=add_phase, phases=phases, tasks=[], quarantined=quarantined, proposals=[], tally=epic._Tally(),
        headroom_usd=None, est_task_usd=0.0,
    )  # fmt: skip

    assert [c["over_guide"] for c in runner.calls] == [True]
    sends = [ln for ln in log.read_text(encoding="utf-8").splitlines() if "--to operator" in ln]
    assert len(sends) == 1
    assert "coxswain://task/t1-probe" in sends[0] and "cost $1.50 of guide $0.60" in sends[0]
    assert [(p["phase"], p["status"]) for p in phases] == [("p1", "complete")]
    assert quarantined == []
