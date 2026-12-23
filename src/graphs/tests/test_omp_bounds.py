"""The omp runner's usage fold, bound check and trace lines on literal events, and its timeout and budget stops on a real child."""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from runner.omp_runner import (
    OmpResult,
    OmpRunner,
    bound_breach,
    breach_message,
    omp_result_line,
    omp_trace_line,
    omp_trace_lines,
    omp_usage,
)
from runner.protocol import RunnerError

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
RATE = {"input": 3.0, "output": 15.0, "cache_read": 0.3}
PROFILE = {
    "profile": "omp",
    "runner": "omp",
    "command": "omp",
    "tiers": {"cheap": "m-cheap", "standard": "m-standard", "deep": "m-deep"},
    "effort": {"cheap": "low", "standard": "medium", "deep": "high"},
    "tools": {"review_adversary": ["Read", "Grep", "Glob"]},
}
PRICED = {**PROFILE, "prices": {"m-cheap": RATE, "m-standard": RATE, "m-deep": RATE}}


def _end(usage: dict, text: str = '{"ok": true}') -> dict:
    return {"type": "message_end", "message": {"role": "assistant", "usage": usage, "content": [{"type": "text", "text": text}]}}


def _stream(*events: dict) -> str:
    return "\n".join(json.dumps(e) for e in events)


# ── pure core ────────────────────────────────────────────────────────────────


def test_usage_folds_the_four_token_counts_and_the_reported_cost():
    stream = _stream(
        _end({"input": 100, "output": 20, "cacheRead": 5, "reasoning": 7, "cost": {"total": 0.25}}),
        _end({"input": 10, "output": 2, "thinking": 3, "cost": {"total": 0.5}}),
    )
    assert omp_usage(stream) == {
        "input_tokens": 110, "output_tokens": 22, "cache_read_tokens": 5, "cache_write_tokens": 0,
        "thinking_tokens": 10, "cost_usd": 0.75,
    }


def test_a_message_with_tokens_and_no_cost_is_priced_from_the_profile():
    stream = _stream(
        _end({"input": 10, "output": 1, "cost": {"total": 0.25}}),
        _end({"input": 2_000_000, "output": 500_000, "cacheRead": 1_000_000}),
    )
    priced = omp_usage(stream, {"m-x": RATE}, "m-x")
    assert priced["cost_usd"] == pytest.approx(0.25 + 6.0 + 7.5 + 0.3)
    assert priced["input_tokens"] == 2_000_010
    assert omp_usage(stream, {"m-x": RATE}, "m-other")["cost_usd"] == 0.25
    assert omp_usage(stream)["cost_usd"] == 0.25


def test_a_breach_is_a_value_naming_the_bound_and_the_totals():
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0, "thinking_tokens": 3, "cost_usd": 0.75}
    assert bound_breach(usage, 1.0, timeout=60, budget_usd=1.0) is None
    assert bound_breach(usage, 1.0, timeout=None, budget_usd=None) is None
    assert bound_breach(usage, 1.0, timeout=60, budget_usd=0.5) == {
        "bound": "budget_usd", "limit": 0.5, "elapsed_s": 1.0, "usage": usage,
    }
    assert bound_breach(usage, 60.0, timeout=60, budget_usd=None) == {
        "bound": "timeout", "limit": 60, "elapsed_s": 60.0, "usage": usage,
    }
    earlier = bound_breach({**usage, "cost_usd": 0.25}, 1.0, timeout=60, budget_usd=0.5, spent=0.5)
    assert earlier is not None and earlier["usage"]["cost_usd"] == 0.75


def test_a_breach_message_names_the_bound_its_limit_and_the_totals():
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 2, "thinking_tokens": 3, "cost_usd": 0.75}
    budget = breach_message("r", {"bound": "budget_usd", "limit": 0.5, "usage": usage})
    assert budget == (
        "node 'r' cost $0.7500, over its budget of $0.5000 "
        "(bound budget_usd; reached input 10, output 5, cache read 2, thinking 3 tokens, $0.7500)"
    )
    timeout = breach_message("r", {"bound": "timeout", "limit": 2, "usage": usage})
    assert timeout.startswith("node 'r' did not finish within 2s (bound timeout; reached input 10")


def test_an_event_becomes_one_trace_line_and_an_empty_one_becomes_none():
    assert omp_trace_line({}) is None
    assert json.loads(omp_trace_line({"type": "session"}) or "") == {"type": "session", "subtype": ""}
    assert json.loads(omp_trace_line(_end({})) or "") == {"type": "message_end", "subtype": "assistant"}
    assert json.loads(omp_result_line({"cost_usd": 0.5}, False)) == {
        "type": "result", "subtype": "error", "is_error": True, "total_cost_usd": 0.5, "usage": {"cost_usd": 0.5},
    }
    lines = omp_trace_lines('{"type": "session"}\nnot json', {}, True)
    assert [json.loads(line)["type"] for line in lines] == ["session", "result"]


# ── edge, against a real child ───────────────────────────────────────────────


def _child(directory: Path, events: list[dict], sleep: float, ignore_term: bool = False) -> Path:
    """A real executable named like omp. It records its pid, ignores SIGTERM when asked, prints `events`, sleeps
    `sleep` seconds, then writes `finished`."""
    (directory / "config.json").write_text(json.dumps({"events": events, "sleep": sleep, "ignore": ignore_term}))
    script = directory / "omp-child"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, signal, time\n"
        "here = pathlib.Path(__file__).parent\n"
        "config = json.loads((here / 'config.json').read_text())\n"
        "if config['ignore']:\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "(here / 'pid').write_text(str(os.getpid()))\n"
        "for event in config['events']:\n"
        "    print(json.dumps(event), flush=True)\n"
        "time.sleep(config['sleep'])\n"
        "(here / 'finished').write_text('done')\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _gone(directory: Path) -> bool:
    try:
        os.kill(int((directory / "pid").read_text()), 0)
    except ProcessLookupError:
        return True
    return False


def _trace_types(path: Path) -> list[str]:
    return [json.loads(line)["type"] for line in path.read_text().splitlines()]


def test_a_child_past_the_budget_is_gone_and_the_error_names_the_budget(tmp_path):
    usage = {"input": 10, "output": 5, "reasoning": 3, "cost": {"total": 0.75}}
    child = _child(tmp_path, [{"type": "session"}, _end(usage)], sleep=30)
    traces = tmp_path / "traces"
    runner = OmpRunner({**PROFILE, "command": str(child)}, cwd=tmp_path, repo_dir=tmp_path, timeout=60, trace_dir=traces)
    started = time.monotonic()
    with pytest.raises(RunnerError, match=r"cost \$0\.7500, over its budget of \$0\.5000 \(bound budget_usd; .*thinking 3") as raised:
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=0.5)
    assert "input 10, output 5" in str(raised.value)
    assert time.monotonic() - started < 15
    assert _gone(tmp_path)
    assert not (tmp_path / "finished").exists()
    (call,) = runner.calls
    assert call["standing"] is False
    assert call["usage"]["thinking_tokens"] == 3 and call["cost_usd"] == 0.75
    assert _trace_types(Path(call["trace"])) == ["session", "message_end", "result"]


def test_a_child_that_ignores_terminate_is_killed_after_the_grace_period(tmp_path):
    child = _child(tmp_path, [_end({"cost": {"total": 0.75}})], sleep=30, ignore_term=True)
    runner = OmpRunner({**PROFILE, "command": str(child)}, cwd=tmp_path, repo_dir=tmp_path, timeout=60, kill_grace=0.5)
    with pytest.raises(RunnerError, match="over its budget"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=0.5)
    assert _gone(tmp_path)
    assert not (tmp_path / "finished").exists()


def test_a_child_that_sleeps_past_the_timeout_is_gone_and_the_error_names_it(tmp_path):
    child = _child(tmp_path, [{"type": "session"}], sleep=30)
    traces = tmp_path / "traces"
    runner = OmpRunner({**PROFILE, "command": str(child)}, cwd=tmp_path, repo_dir=tmp_path, timeout=2, trace_dir=traces)
    with pytest.raises(RunnerError, match=r"did not finish within 2s \(bound timeout; reached input 0"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review")
    assert _gone(tmp_path)
    assert not (tmp_path / "finished").exists()
    (call,) = runner.calls
    assert call["standing"] is False
    assert _trace_types(Path(call["trace"])) == ["session", "result"]


def test_cost_the_profile_prices_counts_toward_the_budget(tmp_path):
    child = _child(tmp_path, [_end({"input": 2_000_000, "output": 500_000, "cacheRead": 1_000_000})], sleep=30)
    runner = OmpRunner({**PRICED, "command": str(child)}, cwd=tmp_path, repo_dir=tmp_path, timeout=60)
    with pytest.raises(RunnerError, match=r"cost \$13\.8000, over its budget of \$1\.0000"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=1.0)
    assert _gone(tmp_path)


def test_a_standing_call_carries_its_totals_on_the_call_and_the_result(tmp_path):
    usage = {"input": 2_000_000, "output": 500_000, "cacheRead": 1_000_000, "reasoning": 7}
    child = _child(tmp_path, [_end(usage)], sleep=0)
    traces = tmp_path / "traces"
    runner = OmpRunner({**PRICED, "command": str(child)}, cwd=tmp_path, repo_dir=tmp_path, trace_dir=traces)
    answer = runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=20.0)
    assert isinstance(answer, OmpResult)
    assert dict(answer) == {"ok": True}
    assert answer.cost_usd == pytest.approx(13.8)
    assert answer.usage is not None and answer.usage["thinking_tokens"] == 7
    (call,) = runner.calls
    assert call["standing"] is True
    assert call["usage"] == answer.usage
    assert _trace_types(Path(call["trace"])) == ["message_end", "result"]
