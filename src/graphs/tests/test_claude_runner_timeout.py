"""A claude run that times out takes its tools with it, so the call is bounded."""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import time
from contextlib import suppress
from pathlib import Path

import pytest

import runner.claude_code_runner as ccr
import runner.claude_stream as claude_stream
from harness.extras_tests import linux_only
from runner.claude_code_runner import ClaudeCodeRunner, _NodeTimeout

PROFILE = {
    "profile": "fake-claude-code",
    "runner": "claude-code",
    "tiers": {"cheap": "haiku", "standard": "sonnet", "deep": "opus"},
    "tools": {"build": ["Read"]},
}
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


def _stand_in(tmp_path: Path, tool: str, delay: float = 0) -> tuple[Path, Path]:
    """A claude that starts `tool`, waits `delay` seconds, records its pid by rename, then hangs."""
    pidfile = tmp_path / "tool.pid"
    script = tmp_path / "claude"
    pause = f"sleep {delay}\n" if delay else ""
    script.write_text(
        f"#!/bin/sh\n{tool} &\n{pause}echo $! > {pidfile}.tmp\nmv {pidfile}.tmp {pidfile}\nsleep 600\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, pidfile


def _read_pid(pidfile: Path, timeout: float = 5.0) -> int:
    """Poll until the pidfile holds a whole integer; fail naming the file and the wait."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return int(pidfile.read_text(encoding="utf-8").strip())
        except (FileNotFoundError, ValueError):
            if time.monotonic() >= deadline:
                pytest.fail(f"the child never wrote its pid to {pidfile} within {timeout:g}s")
            time.sleep(0.05)


def test_a_stand_in_pauses_before_the_pid_write_only_when_given_a_delay(tmp_path: Path) -> None:
    (tmp_path / "slow").mkdir()
    (tmp_path / "fast").mkdir()
    slow, _ = _stand_in(tmp_path / "slow", "true", delay=1)
    fast, _ = _stand_in(tmp_path / "fast", "true")
    slow_text = slow.read_text(encoding="utf-8")
    fast_text = fast.read_text(encoding="utf-8")
    assert slow_text.index("sleep 1\n") < slow_text.index("mv ")
    assert "sleep 1" not in fast_text


def _stat_says_gone(stat_line: str) -> bool:
    """State Z after the last `)` is gone: a zombie still has a readable entry."""
    return stat_line.rsplit(")", 1)[1].split()[0] == "Z"


def _gone(pid: int) -> bool:
    """Read /proc/<pid>/stat; an entry missing or reaped between open and read (ESRCH) is gone."""
    try:
        stat_line = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except (FileNotFoundError, ProcessLookupError):
        return True
    return _stat_says_gone(stat_line)


@pytest.mark.parametrize(
    ("stat_line", "gone"),
    [("123 (sleep) Z 1 123", True), ("123 (sleep) S 1 123", False), ("123 (a b)) Z 1", True)],
    ids=["zombie", "sleeping", "close-paren-in-name"],
)
def test_a_stat_line_is_gone_in_state_z_after_the_last_paren(stat_line: str, gone: bool) -> None:
    assert _stat_says_gone(stat_line) is gone


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not _gone(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return _gone(pid)


def _reap_tool(pidfile: Path) -> None:
    try:
        text = pidfile.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return
    if text:
        with suppress(ProcessLookupError):
            os.kill(int(text), signal.SIGKILL)


@linux_only
def test_a_timeout_kills_a_tool_that_holds_the_pipes_open(tmp_path: Path) -> None:
    script, pidfile = _stand_in(tmp_path, "sleep 600")
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, timeout=2)

    start = time.monotonic()
    try:
        with pytest.raises(_NodeTimeout, match="did not finish within 2s"):
            runner.run(role="plan", schema=SCHEMA, prompt="go")
        elapsed = time.monotonic() - start
        tool_killed = _gone_within(_read_pid(pidfile), 2)
    finally:
        _reap_tool(pidfile)

    assert elapsed < 7
    assert tool_killed, "the tool claude started outlived the timeout: the group was not killed"


@linux_only
def test_a_late_pid_write_is_still_found_and_the_tool_killed(tmp_path: Path) -> None:
    script, pidfile = _stand_in(tmp_path, "sleep 600", delay=1)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, timeout=2)

    start = time.monotonic()
    try:
        with pytest.raises(_NodeTimeout, match="did not finish within 2s"):
            runner.run(role="plan", schema=SCHEMA, prompt="go")
        elapsed = time.monotonic() - start
        tool_killed = _gone_within(_read_pid(pidfile), 2)
    finally:
        _reap_tool(pidfile)

    assert elapsed < 7
    assert tool_killed, "the tool claude started outlived the timeout: the group was not killed"


def test_read_pid_fails_naming_the_pidfile_and_the_wait(tmp_path: Path) -> None:
    pidfile = tmp_path / "never.pid"
    with pytest.raises(pytest.fail.Exception) as failure:
        _read_pid(pidfile, timeout=0.3)
    assert str(failure.value) == f"the child never wrote its pid to {pidfile} within 0.3s"


@linux_only
def test_a_tool_that_left_the_group_cannot_hold_the_call_open(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ccr, "_REAP_SECONDS", 1)
    monkeypatch.setattr(claude_stream, "_REAP_SECONDS", 1)
    script, pidfile = _stand_in(tmp_path, "setsid sleep 600")
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, timeout=2)

    start = time.monotonic()
    try:
        with pytest.raises(_NodeTimeout, match="did not finish within 2s"):
            runner.run(role="plan", schema=SCHEMA, prompt="go")
        elapsed = time.monotonic() - start
        tool_survived = not _gone(_read_pid(pidfile))
    finally:
        _reap_tool(pidfile)

    assert tool_survived, "the tool must outlive the group kill, or the drain fallback was never reached"
    assert elapsed < 7


@linux_only
def test_any_other_error_kills_the_group_closes_the_pipes_and_reraises(tmp_path: Path, monkeypatch) -> None:
    script, pidfile = _stand_in(tmp_path, "sleep 600")
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, timeout=60)
    real = subprocess.Popen
    started: list[subprocess.Popen[str]] = []

    class Interrupted(real):
        def wait(self, timeout=None):
            if started:
                return super().wait(timeout)
            started.append(self)
            deadline = time.monotonic() + 5
            while not pidfile.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            raise RuntimeError("interrupted mid-call")

    monkeypatch.setattr(
        subprocess, "Popen", lambda argv, *a, **kw: (Interrupted if argv[0] == str(script) else real)(argv, *a, **kw)
    )

    try:
        with pytest.raises(RuntimeError, match="interrupted mid-call"):
            runner.run(role="plan", schema=SCHEMA, prompt="go")
        tool_killed = _gone_within(_read_pid(pidfile), 2)
    finally:
        _reap_tool(pidfile)

    (proc,) = started
    assert proc.returncode == -signal.SIGKILL
    assert proc.stdin.closed and proc.stdout.closed and proc.stderr.closed
    assert tool_killed
