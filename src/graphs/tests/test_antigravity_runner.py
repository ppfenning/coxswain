"""Literal cases for the antigravity runner's pure core, its refusal of writers, and its place in the runner factory."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import runner.antigravity_runner as ar
from harness.runners import build_runner
from runner.antigravity_runner import (
    KEYRING_BUS_ENV,
    AntigravityRunner,
    agy_argv,
    agy_call_fields,
    agy_env,
    agy_result,
    failure_kind,
    structured_answer,
    trace_result_event,
    write_refusal,
)
from runner.protocol import RunnerError

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}

SUCCESS = (
    '{"conversation_id":"c-1","status":"SUCCESS","response":"{\\"ok\\":true}","duration_seconds":8.97,"num_turns":2,'
    '"structured_output":{"ok":true},'
    '"usage":{"input_tokens":12521,"output_tokens":301,"thinking_tokens":275,"cache_read_tokens":8053,"total_tokens":12822}}'
)
FAILURE = (
    '{"conversation_id":"c-2","status":"ERROR","response":"","duration_seconds":0.4,"num_turns":0,'
    '"usage":{"input_tokens":0,"output_tokens":0,"thinking_tokens":0,"cache_read_tokens":0,"total_tokens":0},'
    '"error":"weekly quota exhausted for Gemini Models"}'
)
STREAM = "\n".join([
    '{"event":"init","conversation_id":"c-1","init":{"model":"gemini-4-neon-low"}}',
    '{"event":"step_update","step_update":{"conversation_id":"c-1","step_index":1,"state":"DONE","step_type":"agent_response"}}',
    '{"event":"result","result":' + SUCCESS + "}",
])

PROFILE = {
    "profile": "antigravity",
    "runner": "antigravity_cli_runner",
    "command": "agy",
    "tiers": {"cheap": "m-cheap", "standard": "m-standard", "deep": "m-deep"},
    "tools": {"review_adversary": ["Read", "Grep", "Glob"], "build": ["Read", "Write", "Edit", "Bash"]},
}


def test_the_argv_is_a_read_only_json_call_with_the_schema_inline():
    assert agy_argv(
        "agy", "review this", model="m-deep", effort="high", schema=SCHEMA, add_dirs=["/repo", "/repo"],
        streamed=False, timeout_s=1800,
    ) == [
        "agy", "-p", "review this",
        "--output-format", "json",
        "--json-schema", '{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}',
        "--model", "m-deep",
        "--effort", "high",
        "--mode", "plan",
        "--add-dir", "/repo",
        "--print-timeout", "1800s",
    ]


def test_a_traced_call_streams():
    argv = agy_argv("agy", "p", model="m", effort="low", schema=SCHEMA, add_dirs=[], streamed=True, timeout_s=60)
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--add-dir" not in argv


def test_the_child_environment_drops_the_session_bus_and_keeps_the_rest():
    assert agy_env({KEYRING_BUS_ENV: "unix:path=/run/bus", "PATH": "/bin", "HOME": "/h"}) == {"PATH": "/bin", "HOME": "/h"}


def test_a_role_with_a_write_tool_is_refused_and_a_reader_is_not():
    assert write_refusal("review_adversary", ["Read", "Grep", "Glob"]) is None
    message = write_refusal("build", ["Read", "Write", "Bash"])
    assert message is not None
    assert "Bash, Write" in message
    assert "write sandboxing is not built yet" in message


def test_the_json_result_is_the_whole_object():
    assert agy_result(SUCCESS, streamed=False) == json.loads(SUCCESS)


def test_the_stream_result_is_the_last_result_events_body():
    assert agy_result(STREAM, streamed=True) == json.loads(SUCCESS)


def test_output_that_is_not_a_result_reads_as_none():
    assert agy_result("authentication failed or timed out", streamed=False) is None
    assert agy_result("[1, 2]", streamed=False) is None
    assert agy_result('{"event":"init"}\nnot json', streamed=True) is None


def test_a_quota_message_is_a_limit_an_auth_message_is_auth_and_the_rest_is_an_error():
    assert failure_kind("weekly quota exhausted for Gemini Models") == "limit"
    assert failure_kind("RESOURCE_EXHAUSTED: rate limit") == "limit"
    assert failure_kind("authentication failed or timed out") == "auth"
    assert failure_kind("model not found") == "error"


def test_the_answer_is_the_structured_output():
    assert structured_answer(json.loads(SUCCESS)) == {"ok": True}


def test_with_no_structured_output_a_response_that_parses_is_the_answer_and_prose_is_none():
    assert structured_answer({"response": '{"ok": false}'}) == {"ok": False}
    assert structured_answer({"response": "looks fine to me"}) is None
    assert structured_answer({"structured_output": [1]}) is None


def test_the_call_row_names_the_provider_costs_nothing_and_carries_the_tokens():
    assert agy_call_fields("review_adversary", "deep", "m-deep", ["Read"], json.loads(SUCCESS), "t-1") == {
        "role": "review_adversary",
        "provider": "antigravity",
        "task_id": "t-1",
        "tier": "deep",
        "model": "m-deep",
        "tools": ["Read"],
        "cost_usd": 0.0,
        "turns": 2,
        "duration_ms": 8970,
        "input_tokens": 12521,
        "cache_read_tokens": 8053,
        "cache_creation_tokens": 0,
        "input_total": 20574,
        "output_tokens": 301,
        "thinking_tokens": 275,
        "session": "c-1",
    }


def test_a_call_with_no_result_yet_still_has_the_row_shape():
    row = agy_call_fields("r", "cheap", "m", [], {})
    assert (row["provider"], row["cost_usd"], row["turns"], row["duration_ms"], row["input_total"]) == ("antigravity", 0.0, None, None, 0)
    assert "session" not in row


def test_the_trace_result_line_is_the_shape_runs_top_reads():
    assert trace_result_event(json.loads(SUCCESS)) == {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 2,
        "total_cost_usd": 0.0,
        "usage": json.loads(SUCCESS)["usage"],
        "session_id": "c-1",
    }
    failed = trace_result_event(json.loads(FAILURE))
    assert (failed["subtype"], failed["is_error"], failed["result"]) == ("error", True, "weekly quota exhausted for Gemini Models")


def test_run_refuses_a_writer_before_any_call(tmp_path):
    runner = AntigravityRunner(PROFILE, cwd=tmp_path)
    with pytest.raises(RunnerError, match="write sandboxing is not built yet"):
        runner.run(role="build", schema=SCHEMA, prompt="go")
    assert runner.calls == []


def test_a_profile_naming_the_antigravity_runner_builds_it(tmp_path):
    path = tmp_path / "antigravity.yaml"
    path.write_text(json.dumps(PROFILE), encoding="utf-8")
    runner = build_runner(scripted=None, provider_profile=path, workdir=tmp_path, repo=tmp_path / "r")
    assert isinstance(runner, AntigravityRunner)
    assert runner.repo_dir == (tmp_path / "r").resolve()
    assert runner.command == "agy"


# `agy --help` as the operator recorded it from the installed CLI (1.5.25, 2026-12-08). The builder sandbox cannot run
# agy, so this file is the evidence that every flag the runner sends exists, with the values the runner uses.
AGY_HELP = Path(__file__).parent / "fixtures" / "agy-1.5.25-help.txt"


def test_every_flag_the_runner_sends_is_in_the_recorded_agy_help():
    help_text = AGY_HELP.read_text(encoding="utf-8")
    flags = set(re.findall(r"^\s+(-{1,2}[a-z][a-z-]*)\b", help_text, flags=re.M))
    sent = {ar.FLAG_PRINT, ar.FLAG_OUTPUT_FORMAT, ar.FLAG_JSON_SCHEMA, ar.FLAG_MODEL, ar.FLAG_EFFORT, ar.FLAG_MODE,
            ar.FLAG_ADD_DIR, ar.FLAG_PRINT_TIMEOUT}
    assert sent <= flags, sorted(sent - flags)
    output_line = next(line for line in help_text.splitlines() if line.strip().startswith(ar.FLAG_OUTPUT_FORMAT))
    assert ar.OUTPUT_JSON in output_line and ar.OUTPUT_STREAM in output_line
    mode_line = next(line for line in help_text.splitlines() if line.strip().startswith(ar.FLAG_MODE))
    assert ar.READ_ONLY_MODE in mode_line
    timeout_line = next(line for line in help_text.splitlines() if line.strip().startswith(ar.FLAG_PRINT_TIMEOUT))
    assert "0s" in timeout_line, "the time limit takes a duration with a unit, as the runner sends `<n>s`"
