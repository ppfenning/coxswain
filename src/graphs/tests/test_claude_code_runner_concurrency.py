"""Concurrency safety of ClaudeCodeRunner.calls across worker threads sharing one runner."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from runner.claude_code_runner import ClaudeCodeRunner

PROFILE = {
    "command": "claude",
    "tiers": {"cheap": "haiku", "standard": "sonnet", "deep": "opus"},
}
SCHEMA = {
    "type": "object",
    "properties": {
        "patch": {"type": "string"},
        "summary": {"type": "string"},
        "files_touched": {"type": "array", "items": {"type": "string"}},
        "commands_run": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["patch", "summary", "files_touched", "commands_run"],
}


def test_concurrent_runs_do_not_clobber_each_others_calls_slot_or_ledger_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = ClaudeCodeRunner(PROFILE, role_skills={}, cwd=tmp_path)
    a_entered_verify = threading.Event()
    b_finished = threading.Event()
    ledger_rows: list[dict[str, Any]] = []
    ledger_lock = threading.Lock()

    def fake_invoke(
        self: ClaudeCodeRunner,
        *_args: Any,
        task: str | None = None,
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        name = "a.txt" if task == "t-a" else "b.txt"
        patch = f"--- /dev/null\n+++ b/{name}\n@@ -0,0 +1 @@\n+{task}\n"
        out = json.dumps({
            "structured_output": {
                "patch": patch,
                "summary": f"built {task}",
                "files_touched": [name],
                "commands_run": [],
            },
            "total_cost_usd": 0.1 if task == "t-a" else 0.2,
            "num_turns": 1,
            "session_id": f"sess-{task}",
        })
        return subprocess.CompletedProcess([], 0, stdout=out, stderr="")

    def fake_verify(
        self: ClaudeCodeRunner, scratch: Path, task: str | None, patch: str, stdout: str
    ) -> list[dict[str, Any]]:
        if task == "t-a":
            a_entered_verify.set()
            assert b_finished.wait(timeout=5), "Thread B did not finish while Thread A waited in _verify_rows"
        return []

    def fake_ledger(self: ClaudeCodeRunner, call: dict[str, Any], *, ok: bool, error: str | None = None) -> None:
        with ledger_lock:
            ledger_rows.append(dict(call))

    monkeypatch.setattr(ClaudeCodeRunner, "_invoke", fake_invoke)
    monkeypatch.setattr(ClaudeCodeRunner, "_verify_rows", fake_verify)
    monkeypatch.setattr(ClaudeCodeRunner, "_append_call_ledger", fake_ledger)
    # Provide a scratch tree for each threaded build call without needing real git worktrees.
    monkeypatch.setattr(
        ClaudeCodeRunner,
        "_thread",
        lambda self, name, role: {
            "scratch": tmp_path,
            "session": f"sess-{name}",
            "calls": 0,
            "spent_usd": 0.0,
            "reported_usd": 0.0,
            "checkpoint_index": 0,
        },
    )
    monkeypatch.setattr(
        "runner.claude_code_runner._capture_diff",
        lambda scratch: "--- /dev/null\n+++ b/x.txt\n@@ -0,0 +1 @@\n+x\n",
    )
    monkeypatch.setattr(
        "runner.claude_code_runner.reconcile_patch",
        lambda reported, computed: (reported, None),
    )

    errors: list[BaseException] = []

    def run_task(task: str) -> None:
        try:
            if task == "t-b":
                assert a_entered_verify.wait(timeout=5), "Thread A did not reach _verify_rows"
            runner.run(role="build", tier="standard", schema=SCHEMA, prompt=f"build {task}", thread=task, task=task)
            if task == "t-b":
                b_finished.set()
        except BaseException as exc:
            errors.append(exc)
            a_entered_verify.set()
            b_finished.set()

    ta = threading.Thread(target=run_task, args=("t-a",))
    tb = threading.Thread(target=run_task, args=("t-b",))
    ta.start()
    tb.start()
    ta.join(timeout=10)
    tb.join(timeout=10)

    assert errors == []
    assert len(runner.calls) == 2
    by_task = {c["task_id"]: c for c in runner.calls}
    assert set(by_task) == {"t-a", "t-b"}
    assert by_task["t-a"]["files_touched"] == ["a.txt"]
    assert by_task["t-b"]["files_touched"] == ["b.txt"]
    assert by_task["t-a"]["decision"]["ticket_key"] == "t-a"
    assert by_task["t-b"]["decision"]["ticket_key"] == "t-b"

    ledger_by_task = {c["task_id"]: c for c in ledger_rows}
    assert set(ledger_by_task) == {"t-a", "t-b"}
    assert ledger_by_task["t-a"]["files_touched"] == ["a.txt"]
    assert ledger_by_task["t-b"]["files_touched"] == ["b.txt"]
