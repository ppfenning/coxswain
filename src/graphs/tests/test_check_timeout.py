"""A check can carry its own `timeout`; `run_checks` honours it over the argument.

The command runner is faked, except the one test that proves a timeout kills a backgrounded grandchild.
"""

from __future__ import annotations

import contextlib
import os
import select
import signal
import subprocess
import time

import pytest

from harness.checks import fixable_checks, run_checks
from harness.epic import Ctx


class _ExplodingRunner:
    """A model call that fails the test if anything touches it."""

    def __getattr__(self, name):
        pytest.fail(f"model runner touched: {name}")

    def __call__(self, *args, **kwargs):
        pytest.fail("model call made")


def _ctx(tmp_path, cartridge_checks=(), repo_checks=()) -> Ctx:
    return Ctx(
        repo=tmp_path,
        cartridge={"landing_areas": {"checks": list(cartridge_checks)}},
        runner=_ExplodingRunner(),
        specs={},
        run_id="r1",
        date="2026-10-07",
        max_parallel=1,
        ledger_path=tmp_path / "ledger",
        provider_profile="p",
        runs_dir=tmp_path / "runs",
        worktree_root=tmp_path / "wt",
        assume=None,
        fix_attempts=None,
        initiative_id="i",
        default_ref="main",
        environ={},
        repo_checks=list(repo_checks),
    )


def _fake_popen(seen: list):
    class Fake:
        returncode = 0
        pid = 1

        def __init__(self, cmd, **kwargs):
            pass

        def communicate(self, timeout=None):
            seen.append(timeout)
            return "1 passed\n", ""

    return Fake


def test_a_per_check_timeout_overrides_the_argument(tmp_path, monkeypatch) -> None:
    seen: list = []
    monkeypatch.setattr("harness.checks.subprocess.Popen", _fake_popen(seen))
    run_checks(tmp_path, [{"name": "slow", "cmd": "x", "timeout": 7}], timeout=600)
    assert seen == [7]


def test_a_check_with_no_timeout_falls_back_to_the_argument(tmp_path, monkeypatch) -> None:
    seen: list = []
    monkeypatch.setattr("harness.checks.subprocess.Popen", _fake_popen(seen))
    run_checks(tmp_path, [{"name": "quick", "cmd": "x"}], timeout=45)
    assert seen == [45]


def _read_until(fd: int, done, bound: float) -> bool:
    """Read the non-blocking FIFO `fd` until `done(bytes so far, last read)` holds (True) or `bound` seconds pass (False)."""
    seen, deadline = b"", time.monotonic() + bound
    while time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], max(0.0, deadline - time.monotonic()))
        chunk = os.read(fd, 64) if ready else None
        seen += chunk or b""
        if done(seen, chunk):
            return True
        if chunk == b"":
            time.sleep(0.01)  # no writer has opened the FIFO yet: it reads as empty, not as the end
    return False


def _start_clock_once_up(monkeypatch, fifo: int, bound: float, started: list) -> None:
    """Start the timeout clock only once the grandchild said `up` on `fifo`: under load the shell can be slow to start.
    `started` gets (the time, whether `up` came)."""
    real = subprocess.Popen

    class Popen(real):
        waited = False

        def communicate(self, input=None, timeout=None):
            if not self.waited:
                self.waited = True
                up = _read_until(fifo, lambda seen, _: b"up\n" in seen, bound)
                started.append((time.monotonic(), up))
            return super().communicate(input, timeout)

    monkeypatch.setattr("harness.checks.subprocess.Popen", Popen)


# serial: it times a real kill, and `-n auto` load stretches how long the shell takes to start.
@pytest.mark.serial
def test_a_timeout_kills_a_backgrounded_grandchild_holding_the_pipes(tmp_path, monkeypatch) -> None:
    """The grandchild holds a FIFO open for writing. Its read end reaches the end once every writer is closed, which the
    kernel does as the process exits, before any reaper runs. So the death is observed, not inferred from `/proc` after
    a deadline: a zombie nobody reaps or a reused pid cannot make it look alive, as they could in the earlier form."""
    timeout, bound = 1, 60
    os.mkfifo(tmp_path / "held.fifo")
    fifo = os.open(tmp_path / "held.fifo", os.O_RDONLY | os.O_NONBLOCK)
    started: list[tuple[float, bool]] = []
    _start_clock_once_up(monkeypatch, fifo, bound, started)
    cmd = "echo 3 passed\n(echo up >&3; exec sleep 600) 3>held.fifo &\necho $! > grandchild.pid\nwait"
    try:
        [result] = run_checks(tmp_path, [{"name": "bg", "cmd": cmd}], timeout=timeout)
        (clock, up), = started
        elapsed = time.monotonic() - clock
        assert up, "the grandchild never started"
        assert _read_until(fifo, lambda _, chunk: chunk == b"", bound), "the backgrounded sleep outlived the timeout"
    finally:
        with contextlib.suppress(ProcessLookupError, ValueError, OSError):
            os.kill(int((tmp_path / "grandchild.pid").read_text()), signal.SIGKILL)
        os.close(fifo)
    assert elapsed < timeout + 20
    assert result["outcome"] == "timed_out"
    assert result["output_tail"].count("3 passed") == 1
    assert result["passed"] is False
    assert result["exit_code"] is None


@pytest.mark.parametrize("bad", [0, -5, "30", 2.5])
def test_a_bad_per_check_timeout_is_refused_naming_check_and_value(tmp_path, monkeypatch, bad) -> None:
    seen: list = []
    monkeypatch.setattr("harness.checks.subprocess.Popen", _fake_popen(seen))
    with pytest.raises(ValueError, match=rf"'slow'.*{bad!r}"):
        run_checks(tmp_path, [{"name": "slow", "cmd": "x", "timeout": bad}])
    assert seen == []


def test_fixable_checks_keeps_the_timeout_in_the_fix_entry() -> None:
    checks = [
        {"name": "fmt", "cmd": "x", "fix": "y", "timeout": 90},
        {"name": "lint", "cmd": "x", "fix": "z"},
    ]
    assert fixable_checks(checks) == [
        {"name": "fmt", "cmd": "y", "timeout": 90},
        {"name": "lint", "cmd": "z"},
    ]


@pytest.mark.parametrize("bad", [0, -5, "soon", 2.5])
def test_a_ctx_with_a_bad_check_timeout_is_refused_before_any_model_call(tmp_path, bad) -> None:
    with pytest.raises(ValueError, match=r"'slow'"):
        _ctx(tmp_path, cartridge_checks=[{"name": "slow", "cmd": "x", "timeout": bad}])


def test_a_ctx_with_a_bad_timeout_in_a_repo_check_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match=r"'repo-slow'"):
        _ctx(tmp_path, repo_checks=[{"name": "repo-slow", "cmd": "y", "timeout": 0}])


def test_a_ctx_with_valid_timeouts_builds(tmp_path) -> None:
    checks = [{"name": "slow", "cmd": "x", "timeout": 7}, {"name": "quick", "cmd": "y"}]
    assert _ctx(tmp_path, cartridge_checks=checks).checks == checks
