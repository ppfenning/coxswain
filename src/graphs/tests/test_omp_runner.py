"""Literal cases for the omp runner's pure core, its refusal of writers, its retry, and its place in the factory."""

from __future__ import annotations

import json
import stat
import sys
import time
from pathlib import Path

import pytest

from harness.runners import build_runner
from runner.omp_runner import (
    OmpRunner,
    omp_argv,
    omp_final_text,
    omp_tools,
    omp_trace_line,
    omp_usage,
    shape_object,
    unpriced_message_error,
    write_refusal,
)
from runner.protocol import RunnerError

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
SHIPPED = Path(__file__).resolve().parents[2] / "cartridges" / "providers" / "omp.yaml"

PROFILE = {
    "profile": "omp",
    "omp_profile": "work",
    "runner": "omp",
    "command": "omp",
    "tiers": {"cheap": "m-cheap", "standard": "m-standard", "deep": "m-deep"},
    "effort": {"cheap": "low", "standard": "medium", "deep": "high"},
    "tools": {"review_adversary": ["Read", "Grep", "Glob"], "build": ["Read", "Write", "Edit", "Bash"]},
}


def _message(text: str) -> str:
    return json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})


def test_the_claude_code_read_tools_map_to_omp_lowercase_names_and_nothing_else_does():
    assert omp_tools(["Read", "Grep", "Glob"]) == ["read", "grep", "glob"]
    assert omp_tools(["Read", "Read", "Bash", "Write", "WebFetch"]) == ["read"]


def test_the_argv_of_a_review_role_holds_every_flag_and_none_of_the_write_tools():
    argv = omp_argv(
        "omp", "review this", model="m-deep", thinking="high", cwd="/work", tools=["Read", "Grep", "Glob"], profile="work"
    )
    assert argv == [
        "omp", "-p", "review this", "--mode", "json",
        "--profile", "work",
        "--model", "m-deep",
        "--thinking", "high",
        "--cwd", "/work",
        "--no-tools", "--tools", "read,grep,glob",
        "--no-session", "--no-skills", "--no-rules", "--no-context-files", "--no-extensions",
    ]
    assert not {"write", "edit", "bash"} & set(argv)


@pytest.mark.parametrize(
    ("tools", "tools_flag"),
    [(["Read"], ["--tools", "read"]), ([], []), (["Bash", "Write"], [])],
)
def test_with_no_profile_there_is_no_profile_flag_and_only_read_tools_are_granted(tools, tools_flag):
    argv = omp_argv("omp", "p", model="m", thinking="low", cwd="/w", tools=tools)
    assert "--profile" not in argv
    assert argv[argv.index("--no-tools") + 1 :][: len(tools_flag)] == tools_flag
    assert ("--tools" in argv) == bool(tools_flag)


def test_a_stream_sums_tokens_and_cost_over_its_assistant_messages_only():
    def end(role: str, usage: dict) -> str:
        return json.dumps({"type": "message_end", "message": {"role": role, "content": "x", "usage": usage}})

    stdout = "\n".join(
        [
            end("assistant", {"input": 100, "output": 20, "cacheRead": 5, "cacheWrite": 1, "cost": {"total": 0.25}}),
            "not json",
            end("user", {"input": 999, "cost": {"total": 9.0}}),
            end("assistant", {"input": 10, "output": 2, "cost": {"total": 0.5}}),
            json.dumps({"type": "agent_end", "messages": [{"role": "assistant", "usage": {"input": 7777}}]}),
        ]
    )
    assert omp_usage(stdout) == {
        "input_tokens": 110, "output_tokens": 22, "cache_read_tokens": 5, "cache_write_tokens": 1,
        "thinking_tokens": 0, "cost_usd": 0.75, "unpriced": 0,
    }
    assert omp_usage("") == {
        "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
        "thinking_tokens": 0, "cost_usd": 0, "unpriced": 0,
    }


def test_a_non_mapping_message_in_an_event_still_gets_a_trace_line():
    assert json.loads(omp_trace_line({"type": "x", "message": "oops"}) or "") == {"type": "x", "subtype": ""}


def test_the_final_assistant_text_is_the_last_one_in_the_stream():
    stdout = "\n".join(
        [
            json.dumps({"type": "session", "id": "s-1"}),
            "",
            "not json at all",
            _message("first"),
            json.dumps({"type": "tool_result", "message": {"role": "tool", "content": "ignored"}}),
            _message("second"),
        ]
    )
    assert omp_final_text(stdout) == "second"


def test_a_closing_event_that_repeats_the_conversation_ends_on_the_final_answer():
    closing = {
        "type": "agent_end",
        "messages": [
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": "draft"},
            {"role": "assistant", "content": [{"type": "text", "text": "final"}]},
        ],
    }
    assert omp_final_text(json.dumps(closing)) == "final"


def test_a_stream_with_no_assistant_text_reads_as_none():
    assert omp_final_text("") is None
    assert omp_final_text('{"type":"session"}\n[1, 2]\n') is None


def test_a_bare_object_and_a_fenced_one_are_both_extracted():
    assert shape_object('{"ok": true}', SCHEMA) == ({"ok": True}, [])
    assert shape_object('Here it is:\n```json\n{"ok": false}\n```\n', SCHEMA) == ({"ok": False}, [])
    assert shape_object('Sure. {"ok": true} Done.', SCHEMA) == ({"ok": True}, [])


def test_text_with_no_object_and_an_object_that_breaks_the_schema_return_their_errors():
    assert shape_object("no json here", SCHEMA) == (None, ["$: no JSON object found in the reply"])
    assert shape_object('{"ok": "yes"}', SCHEMA) == (None, ["$.ok: expected boolean, got string"])
    assert shape_object("{}", SCHEMA) == (None, ["$: missing required key 'ok'"])


def test_a_role_with_a_write_tool_is_refused_and_a_reader_is_not():
    assert write_refusal("review_adversary", ["Read", "Grep", "Glob"]) is None
    message = write_refusal("build", ["Read", "Write", "Bash"])
    assert message is not None
    assert "Bash, Write" in message
    assert "write seats arrive in a later phase" in message


def test_the_runner_refuses_a_write_role_before_any_call(tmp_path):
    runner = OmpRunner(PROFILE, cwd=tmp_path, repo_dir=tmp_path)
    with pytest.raises(RunnerError, match="write seats arrive in a later phase"):
        runner.run(role="build", schema=SCHEMA, prompt="go")
    assert runner.calls == []


def test_a_profile_naming_the_omp_runner_builds_it_through_the_dispatch_table(tmp_path):
    path = tmp_path / "omp.yaml"
    path.write_text(json.dumps(PROFILE), encoding="utf-8")
    runner = build_runner(scripted=None, provider_profile=path, workdir=tmp_path, repo=tmp_path / "r")
    assert isinstance(runner, OmpRunner)
    assert runner.repo_dir == (tmp_path / "r").resolve()
    assert runner.omp_profile == "work"


def test_the_shipped_template_builds_a_runner_that_passes_no_profile_flag_and_grants_only_read_tools(tmp_path):
    runner = build_runner(scripted=None, provider_profile=SHIPPED, workdir=tmp_path, repo=tmp_path)
    assert isinstance(runner, OmpRunner)
    assert runner.omp_profile is None
    assert runner.tools["review_charter"] == ["Read", "Grep", "Glob"]
    assert write_refusal("review_charter", runner.tools["review_charter"]) is None


def _stub_omp(directory: Path, replies: list[str], cost: float = 0.25, delay: float = 0.0) -> Path:
    """A real executable named like omp: each call writes its argv to `seen-N` and prints the next reply as NDJSON,
    with a usage of 10 tokens in, 5 out and `cost` dollars. It then sleeps `delay` seconds and writes `finished`."""
    (directory / "replies.json").write_text(
        json.dumps({"replies": replies, "cost": cost, "delay": delay}), encoding="utf-8"
    )
    script = directory / "omp-stub"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys, time\n"
        "here = pathlib.Path(__file__).parent\n"
        "n = len(list(here.glob('seen-*')))\n"
        "(here / f'seen-{n}').write_text(json.dumps(sys.argv))\n"
        "config = json.loads((here / 'replies.json').read_text())\n"
        "replies = config['replies']\n"
        "text = replies[min(n, len(replies) - 1)]\n"
        "usage = {'input': 10, 'output': 5, 'cost': {'total': config['cost']}}\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'usage': usage, "
        "'content': [{'type': 'text', 'text': text}]}}), flush=True)\n"
        "time.sleep(config['delay'])\n"
        "(here / 'finished').write_text('done')\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _seen(directory: Path) -> list[list[str]]:
    return [json.loads(p.read_text()) for p in sorted(directory.glob("seen-*"))]


def test_a_valid_first_answer_is_returned_after_one_call(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": true}'])
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path)
    answer = runner.run(role="review_adversary", schema=SCHEMA, prompt="review")
    assert dict(answer) == {"ok": True}
    (argv,) = _seen(tmp_path)
    assert argv[argv.index("--profile") + 1] == "work"
    assert argv[argv.index("--cwd") + 1] == str(tmp_path.resolve())
    assert argv[argv.index("--tools") + 1] == "read,grep,glob"
    assert "m-" in argv[argv.index("--model") + 1]
    assert '"ok"' in argv[2]
    assert [c["role"] for c in runner.calls] == ["review_adversary"]
    assert runner.calls[0]["provider"] == "omp"
    assert runner.calls[0]["usage"] == {
        "input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0, "cache_write_tokens": 0,
        "thinking_tokens": 0, "cost_usd": 0.25, "unpriced": 0,
    }
    assert "trace" not in runner.calls[0]


def test_a_trace_dir_gets_one_file_per_call_ending_on_its_result_line(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": true}'])
    traces = tmp_path / "traces"
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path, trace_dir=traces)
    runner.run(role="review_adversary", schema=SCHEMA, prompt="review")
    runner.run(role="review_adversary", schema=SCHEMA, prompt="review again")
    assert sorted(p.name for p in traces.iterdir()) == ["review_adversary-1.jsonl", "review_adversary-2.jsonl"]
    last = json.loads((traces / "review_adversary-1.jsonl").read_text().splitlines()[-1])
    assert (last["type"], last["subtype"], last["total_cost_usd"]) == ("result", "success", 0.25)
    assert runner.calls[0]["trace"] == str(traces / "review_adversary-1.jsonl")


def test_a_call_whose_cost_passes_the_budget_fails_the_node_and_keeps_its_usage(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": true}'], cost=0.75)
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path)
    with pytest.raises(RunnerError, match=r"cost \$0\.7500, over its budget of \$0\.5000"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=0.5)
    assert len(_seen(tmp_path)) == 1
    assert runner.calls[0]["usage"]["cost_usd"] == 0.75
    assert runner.calls[0].get("decision") is None


def test_a_call_that_passes_its_budget_while_running_is_killed_before_it_finishes(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": true}'], cost=0.75, delay=30.0)
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path, timeout=60)
    started = time.monotonic()
    with pytest.raises(RunnerError, match=r"cost \$0\.7500, over its budget of \$0\.5000"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=0.5)
    assert time.monotonic() - started < 15
    assert not (tmp_path / "finished").exists()
    assert runner.calls[0]["usage"]["cost_usd"] == 0.75


def test_a_call_that_outlasts_the_timeout_is_killed_and_reported(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": true}'], delay=30.0)
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path, timeout=1)
    started = time.monotonic()
    with pytest.raises(RunnerError, match="did not finish within 1s"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review")
    assert time.monotonic() - started < 15
    assert not (tmp_path / "finished").exists()


def test_the_cost_of_a_retry_counts_toward_the_same_budget(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": "yes"}', '{"ok": true}'], cost=0.25)
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path)
    with pytest.raises(RunnerError, match="over its budget"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=0.4)
    assert len(_seen(tmp_path)) == 2
    assert runner.calls[0]["usage"]["cost_usd"] == 0.5


def _end(usage: dict) -> str:
    return json.dumps({"type": "message_end", "message": {"role": "assistant", "content": "x", "usage": usage}})


@pytest.mark.parametrize(
    ("usage", "prices", "expected"),
    [
        ({"input": 10, "output": 5}, {}, 1),
        ({"input": 10, "output": 5, "cost": {"total": 0.0}}, {"m-other": {"input": 1, "output": 1}}, 1),
        ({"input": 10, "output": 5}, {"m-x": {"input": 1, "output": 1}}, 0),
        ({"input": 10, "output": 5, "cost": {"total": 0.25}}, {}, 0),
        ({"input": 0, "output": 0}, {}, 0),
    ],
)
def test_a_message_with_tokens_and_no_cost_and_no_price_is_unpriced(usage, prices, expected):
    assert omp_usage(_end(usage), prices, "m-x")["unpriced"] == expected


def test_a_user_message_or_an_empty_stream_is_never_unpriced():
    user = json.dumps({"type": "message_end", "message": {"role": "user", "usage": {"input": 9}}})
    assert omp_usage(user, {}, "m-x")["unpriced"] == 0
    assert omp_usage("", {}, "m-x")["unpriced"] == 0


def test_the_unpriced_error_names_the_node_the_model_and_the_budget():
    text = unpriced_message_error("review_adversary", "m-x", 0.5)
    assert text.startswith("node 'review_adversary' has a $0.5000 budget but model 'm-x' reported no cost")


def test_a_budgeted_call_whose_model_reports_no_cost_and_has_no_price_is_refused_and_killed(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": true}'], cost=0.0, delay=30.0)
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path, timeout=60)
    started = time.monotonic()
    with pytest.raises(RunnerError, match="has no price"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review", budget_usd=0.5)
    assert time.monotonic() - started < 15
    assert not (tmp_path / "finished").exists()
    assert [c["role"] for c in runner.calls] == ["review_adversary"]


def test_a_call_with_no_budget_runs_on_when_its_model_reports_no_cost_and_has_no_price(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": true}'], cost=0.0)
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path)
    assert dict(runner.run(role="review_adversary", schema=SCHEMA, prompt="review")) == {"ok": True}


def test_an_answer_that_fails_the_schema_is_retried_once_with_the_error_appended(tmp_path):
    stub = _stub_omp(tmp_path, ['{"ok": "yes"}', '{"ok": true}'])
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path)
    answer = runner.run(role="review_adversary", schema=SCHEMA, prompt="review")
    assert dict(answer) == {"ok": True}
    first, second = _seen(tmp_path)
    assert "$.ok: expected boolean, got string" in second[2]
    assert "$.ok: expected boolean" not in first[2]


def test_an_answer_that_fails_twice_raises_after_exactly_two_calls(tmp_path):
    stub = _stub_omp(tmp_path, ["not json", '{"ok": "still wrong"}'])
    runner = OmpRunner({**PROFILE, "command": str(stub)}, cwd=tmp_path, repo_dir=tmp_path)
    with pytest.raises(RunnerError, match=r"after one retry: \$\.ok: expected boolean, got string"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review")
    assert len(_seen(tmp_path)) == 2
    assert [c["role"] for c in runner.calls] == ["review_adversary"]
    assert runner.calls[0].get("decision") is None


def test_a_missing_command_raises_a_runner_error(tmp_path):
    runner = OmpRunner({**PROFILE, "command": str(tmp_path / "no-such-omp")}, cwd=tmp_path, repo_dir=tmp_path)
    with pytest.raises(RunnerError, match="not found"):
        runner.run(role="review_adversary", schema=SCHEMA, prompt="review")
