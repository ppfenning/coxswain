"""Literal cases for the omp runner's pure core, its refusal of writers, its retry, and its place in the factory."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from harness.runners import _runner_factory, build_runner
from runner.omp_runner import (
    OmpRunner,
    omp_argv,
    omp_env,
    omp_final_text,
    omp_tools,
    shape_object,
    write_refusal,
)
from runner.protocol import RunnerError

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}

PROFILE = {
    "profile": "work",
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


def test_the_argv_leaves_out_the_profile_flag_when_the_profile_sets_none():
    argv = omp_argv("omp", "p", model="m", thinking="low", cwd="/w", tools=["Read"])
    assert "--profile" not in argv
    assert argv[argv.index("--tools") + 1] == "read"


def test_a_role_with_no_read_tool_gets_no_tools_flag_at_all():
    argv = omp_argv("omp", "p", model="m", thinking="low", cwd="/w", tools=[])
    assert "--no-tools" in argv
    assert "--tools" not in argv


def test_the_child_environment_is_a_copy_of_the_one_passed_in():
    source = {"PATH": "/bin", "HOME": "/h"}
    env = omp_env(source)
    assert env == source
    assert env is not source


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
    assert _runner_factory("omp").__name__ == "_omp"


def _stub_omp(directory: Path, replies: list[str]) -> Path:
    """A real executable named like omp: each call writes its argv to `seen-N` and prints the next reply as NDJSON."""
    (directory / "replies.json").write_text(json.dumps(replies), encoding="utf-8")
    script = directory / "omp-stub"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "here = pathlib.Path(__file__).parent\n"
        "n = len(list(here.glob('seen-*')))\n"
        "(here / f'seen-{n}').write_text(json.dumps(sys.argv))\n"
        "replies = json.loads((here / 'replies.json').read_text())\n"
        "text = replies[min(n, len(replies) - 1)]\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}}))\n",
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
