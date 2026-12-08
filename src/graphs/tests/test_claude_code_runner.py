"""The headless Claude Code runner, against a fake `claude` that records what it was asked.

No real Claude Code is invoked. A shell script standing in for the binary
writes its argv and stdin to a file and prints whatever JSON the test told it
to, so every assertion here is about the CONTRACT — which flags, which model,
which tools, what came back — and none of it needs a login.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from harness.store_migrate import open_store
from harness.store_read import calls as store_calls
from harness.store_write import Store
from harness.worktree import apply_patch as apply_harness_patch
from runner import RunnerError
from runner.claude_code_runner import (
    ClaudeCodeRunner,
    _alt_model_for,
    _init_facts,
    _parse_version,
    _runaway_threshold,
    _trace_cost,
    _version_violations,
    is_safeguard_refusal,
)
from runner.claude_cost import call_cost, call_summary, next_spent, self_reported_commands, trace_commands
from runner.claude_scratch import (
    _DIFF_CMD,
    _run_verify,
    apply_reported_patch,
    child_env,
    files_touched_from_patch,
    reconcile_patch,
    redirect_paths,
)
from runner.decision_log import RouterDecision, to_row
from runner.protocol import BudgetStop, Capability, LimitStop, ProviderProfile, resolve_profile
from runner.scripted import ScriptedRunner

# An empty tuple has no checkpoint left to target, so the session sends no
# guide-derived limit. Spend-accounting tests read the node cap's limit off argv.
PLAIN_SLICE: tuple[float, ...] = ()

PROFILE = {
    "profile": "fake-claude-code",
    "runner": "claude-code",
    "tiers": {"cheap": "haiku", "standard": "sonnet", "deep": "opus"},
    "tools": {
        "build": ["Read", "Grep", "Glob"],
        "work_item_arm": ["Read", "Write", "Edit"],
    },
}

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


@pytest.fixture
def fake_claude(tmp_path: Path):
    """A stand-in binary. Returns (bin_path, record_path, set_output)."""
    record = tmp_path / "record.json"
    output = tmp_path / "output.json"
    helper = tmp_path / "record.py"
    helper.write_text(
        "import json, sys, pathlib\n"
        f"json.dump({{'argv': sys.argv[1:], 'stdin': sys.stdin.read()}}, open({str(record)!r}, 'w'))\n"
        "if pathlib.Path('.git').exists():\n"
        "    pathlib.Path('built.txt').write_text('edited\\n')\n",
        encoding="utf-8",
    )
    script = tmp_path / "claude"
    shell_file = tmp_path / "shell.txt"
    # stdin must pass straight through to the recorder — a heredoc here would
    # replace it, which is precisely the thing one of the tests checks.
    script.write_text(
        f"#!/bin/sh\nprintf %s \"$SHELL\" > {shell_file}\npython3 {helper} \"$@\"\ncat {output}\n", encoding="utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def set_output(payload) -> None:
        output.write_text(json.dumps(payload), encoding="utf-8")

    set_output({"type": "result", "is_error": False, "structured_output": {"ok": True}, "total_cost_usd": 0.01, "num_turns": 1})
    return script, record, set_output


@pytest.fixture
def conn():
    c = open_store("sqlite:///:memory:", "2026-09-24T00:00:00Z")
    yield c
    c.close()


def runner_for(fake_claude, tmp_path: Path, **kwargs) -> ClaudeCodeRunner:
    script, _, _ = fake_claude
    return ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, **kwargs)


def recorded(fake_claude) -> dict:
    _, record, _ = fake_claude
    return json.loads(record.read_text(encoding="utf-8"))


ENVIRON = {"SHELL": "/usr/bin/zsh", "PATH": "p"}


def test_child_env_sets_shell_to_bash_and_keeps_the_rest() -> None:
    assert child_env(ENVIRON, "/bin/bash") == {"SHELL": "/bin/bash", "PATH": "p"}
    assert ENVIRON == {"SHELL": "/usr/bin/zsh", "PATH": "p"}
    assert child_env(ENVIRON, None) == {"SHELL": "/usr/bin/zsh", "PATH": "p"}


def test_child_env_token_replaces_a_different_value_in_the_environment() -> None:
    environ = {**ENVIRON, "CLAUDE_CODE_OAUTH_TOKEN": "old"}
    assert child_env(environ, "/bin/bash", "new") == {
        "SHELL": "/bin/bash",
        "PATH": "p",
        "CLAUDE_CODE_OAUTH_TOKEN": "new",
    }
    assert environ["CLAUDE_CODE_OAUTH_TOKEN"] == "old"


def test_child_env_token_is_added_when_the_environment_has_none() -> None:
    assert child_env(ENVIRON, None, "new") == {
        "SHELL": "/usr/bin/zsh",
        "PATH": "p",
        "CLAUDE_CODE_OAUTH_TOKEN": "new",
    }


def test_child_env_without_a_token_keeps_the_exported_value() -> None:
    environ = {**ENVIRON, "CLAUDE_CODE_OAUTH_TOKEN": "old"}
    assert child_env(environ, None, None) == environ


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not on PATH")
def test_the_child_sees_bash_as_its_shell(fake_claude, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SHELL", "/usr/bin/zsh")
    runner_for(fake_claude, tmp_path).run(role="plan", schema=SCHEMA, prompt="go")
    assert (tmp_path / "shell.txt").read_text(encoding="utf-8").endswith("bash")


# ── the invocation ───────────────────────────────────────────────────────────


def test_the_invocation_carries_the_tier_the_prompt_the_schema_and_an_isolated_session(fake_claude, tmp_path) -> None:
    """Measured: ~52k input tokens per node with the login's MCP schemas loaded, ~1k without."""
    runner = runner_for(fake_claude, tmp_path)
    runner.run(role="plan", tier="deep", schema=SCHEMA, prompt="the prompt, verbatim")
    rec = recorded(fake_claude)
    argv = rec["argv"]
    assert argv[argv.index("--model") + 1] == "opus"
    assert argv[argv.index("--effort") + 1] == "xhigh"
    assert "-p" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--output-format") + 1] == "json"
    assert rec["stdin"] == "the prompt, verbatim"
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA
    assert "--strict-mcp-config" in argv
    assert json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": {}}
    assert argv[argv.index("--setting-sources") + 1] == ""


@pytest.mark.parametrize(
    ("role", "tools_after_flag", "permission_mode"),
    [
        pytest.param("plan", [""], None, id="no-grant-no-tools"),
        pytest.param("build", ["Read", "Grep", "Glob"], None, id="read-only-grant-needs-no-permission-mode"),
        pytest.param("work_item_arm", None, "acceptEdits", id="write-tools-accept-edits"),
    ],
)
def test_a_role_gets_its_granted_tools_last_and_edits_accepted_only_for_write_tools(
    fake_claude, tmp_path, role, tools_after_flag, permission_mode
) -> None:
    runner_for(fake_claude, tmp_path).run(role=role, schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    if tools_after_flag is not None:
        assert argv[argv.index("--tools") + 1 :] == tools_after_flag
    if permission_mode is None:
        assert "--permission-mode" not in argv
    else:
        assert argv[argv.index("--permission-mode") + 1] == permission_mode


def test_a_task_kwarg_is_stamped_onto_the_call_as_task_id_and_none_without_one(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    runner.run(role="build", schema=SCHEMA, prompt="go", task="t1-probe")
    assert runner.calls[-1]["task_id"] == "t1-probe"
    runner.run(role="build", schema=SCHEMA, prompt="go")
    assert runner.calls[-1]["task_id"] is None


def test_the_skill_body_and_context_lead_the_system_prompt(fake_claude, tmp_path) -> None:
    body = tmp_path / "SKILL.md"
    body.write_text("# the craft\n", encoding="utf-8")
    pack = tmp_path / "conventions.md"
    pack.write_text("# the rules\n", encoding="utf-8")
    runner = runner_for(fake_claude, tmp_path, role_skills={"plan": str(body)})
    runner.run(role="plan", schema=SCHEMA, prompt="go", context=[str(pack)])
    argv = recorded(fake_claude)["argv"]
    system = argv[argv.index("--system-prompt") + 1]
    assert system.index("# the craft") < system.index("# the rules") < system.index("<workspace>")
    assert str(tmp_path) in system, "the node is told where the work store is"


def test_repo_dir_is_added_and_named(fake_claude, tmp_path) -> None:
    """Handoff once quarantined every task for 'no changes present in the repo'."""
    repo = tmp_path / "repo"
    repo.mkdir()
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert argv[argv.index("--add-dir") + 1] == str(repo.resolve())
    assert str(repo.resolve()) in argv[argv.index("--system-prompt") + 1]
    runner.run(role="handoff", schema=SCHEMA, prompt="go")
    system = recorded(fake_claude)["argv"]
    assert "NOT applied in that checkout" in system[system.index("--system-prompt") + 1]


def test_repo_dir_is_a_plain_attribute_the_driver_may_move(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    assert "--add-dir" not in recorded(fake_claude)["argv"]
    later = tmp_path / "phase-worktree"
    later.mkdir()
    runner.repo_dir = later
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert argv[argv.index("--add-dir") + 1] == str(later)


def test_a_missing_context_pack_is_named(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    with pytest.raises(RunnerError, match="context pack"):
        runner.run(role="plan", schema=SCHEMA, prompt="go", context=[str(tmp_path / "absent.md")])


# ── what comes back ──────────────────────────────────────────────────────────


def test_structured_output_is_the_result_and_result_text_is_the_fallback(fake_claude, tmp_path) -> None:
    _, _, set_output = fake_claude
    runner = runner_for(fake_claude, tmp_path)
    assert dict(runner.run(role="plan", schema=SCHEMA, prompt="go")) == {"ok": True}
    assert runner.calls[-1]["model"] == "sonnet" and runner.calls[-1]["cost_usd"] == 0.01
    set_output({"is_error": False, "structured_output": None, "result": json.dumps({"ok": False})})
    assert dict(runner.run(role="plan", schema=SCHEMA, prompt="go")) == {"ok": False}


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        pytest.param({"is_error": False, "structured_output": [1, 2, 3]}, "expected an object", id="non-object"),
        pytest.param(
            {"is_error": False, "structured_output": None, "result": "I could not decide."}, "not JSON", id="prose"
        ),
    ],
)
def test_an_answer_that_is_not_a_json_object_is_refused(fake_claude, tmp_path, payload, reason) -> None:
    _, _, set_output = fake_claude
    set_output(payload)
    with pytest.raises(RunnerError, match=reason):
        runner_for(fake_claude, tmp_path).run(role="plan", schema=SCHEMA, prompt="go")


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"is_error": True, "result": "Not logged in · Please run /login"}, id="reason"),
        pytest.param({"is_error": True, "subtype": "error_max_turns", "result": None, "num_turns": 40}, id="subtype"),
    ],
)
def test_a_claude_error_is_a_plain_runner_error_carrying_its_cause_and_records_no_decision(
    fake_claude, tmp_path, payload
) -> None:
    _, _, set_output = fake_claude
    set_output(payload)
    runner = runner_for(fake_claude, tmp_path)
    cause = payload.get("subtype") or "Not logged in"
    with pytest.raises(RunnerError, match=cause) as exc_info:
        runner.run(role="build", schema=SCHEMA, prompt="go")
    assert not isinstance(exc_info.value, LimitStop)
    assert "failed in claude" in str(exc_info.value)
    assert all("decision" not in call for call in runner.calls)


def test_an_unknown_tier_is_named(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    with pytest.raises(RunnerError, match="no model for tier 'huge'"):
        runner.run(role="plan", tier="huge", schema=SCHEMA, prompt="go")


def test_a_missing_binary_is_named(tmp_path) -> None:
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(tmp_path / "nope"), cwd=tmp_path)
    with pytest.raises(RunnerError, match="not found"):
        runner.run(role="plan", schema=SCHEMA, prompt="go")


def test_a_profile_without_tiers_is_refused() -> None:
    with pytest.raises(RunnerError, match="no tiers"):
        ClaudeCodeRunner({"runner": "claude-code"})


def test_the_runner_declares_the_full_capability_set_so_a_resume_role_resolves_with_no_fallback() -> None:
    assert set(ClaudeCodeRunner(PROFILE).capabilities) == {c.value for c in Capability}
    assert ClaudeCodeRunner(PROFILE).capabilities["resume"] is True
    profile = ProviderProfile(capabilities=ClaudeCodeRunner(PROFILE).capabilities, tiers=PROFILE["tiers"])
    resolved, fallback = resolve_profile(profile, role="build", tier="cheap", required=[Capability.RESUME])
    assert resolved is profile
    assert fallback is None


# ── selection ────────────────────────────────────────────────────────────────


def test_build_runner_picks_this_runner_from_the_profile(tmp_path) -> None:
    from harness.runners import build_runner

    profile = tmp_path / "cc.yaml"
    profile.write_text("profile: cc\nrunner: claude-code\ntiers: {cheap: haiku, standard: sonnet, deep: opus}\n", encoding="utf-8")
    runner = build_runner(scripted=None, provider_profile=profile, workdir=tmp_path, repo=tmp_path / "r")
    assert isinstance(runner, ClaudeCodeRunner)
    assert runner.cwd == tmp_path.resolve()
    assert runner.repo_dir == (tmp_path / "r").resolve()


# ── isolation and cost ───────────────────────────────────────────────────────


def test_the_profile_may_set_effort_per_tier(fake_claude, tmp_path) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, "effort": {"deep": "high"}}, claude_bin=str(script), cwd=tmp_path)
    runner.run(role="plan", tier="deep", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert argv[argv.index("--effort") + 1] == "high"
    runner.run(role="plan", tier="cheap", schema=SCHEMA, prompt="go")
    assert recorded(fake_claude)["argv"][recorded(fake_claude)["argv"].index("--effort") + 1] == "low", "unset tiers keep the default"


def test_usage_is_recorded_per_call_and_summarised(fake_claude, tmp_path) -> None:
    from harness.usage import summarize

    _, _, set_output = fake_claude
    set_output({"is_error": False, "structured_output": {"ok": True}, "total_cost_usd": 0.02, "num_turns": 3,
                "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50}})
    runner = runner_for(fake_claude, tmp_path)
    first = runner.run(role="plan", schema=SCHEMA, prompt="go")
    runner.run(role="review_charter", tier="deep", schema=SCHEMA, prompt="go")
    call = runner.calls[0]
    assert call["decision"] == to_row(first.decision) and call["decision"]["role"] == "plan"
    assert (call["input_tokens"], call["cache_read_tokens"], call["input_total"], call["output_tokens"]) == (100, 900, 1000, 50)
    summary = summarize(runner.calls)
    assert summary["calls"] == 2 and summary["cost_usd"] == 0.04 and summary["input_total"] == 2000
    assert summary["cache_read_tokens"] == 1800, "the split survives the summary"
    assert set(summary["by_model"]) == {"sonnet", "opus"}


def test_a_shadow_tagged_decision_reaches_the_ledger(fake_claude, tmp_path, conn) -> None:
    from harness.runners import _DelegatingFastPath
    from runner.system_one import Answer, Noul, RoleSetting, RoleSpec

    class Decider:
        def decide(self, question, state):
            return Answer("noul", "yes", {"yes": 0.9}, 0.9)

    spec = RoleSpec(build=lambda req: (Noul("ok?"), {}), render=lambda a: {"ok": True}, agrees=lambda a, r: r["ok"] is True)
    inner = runner_for(fake_claude, tmp_path, runs_dir=tmp_path / "runs", run_id="r1", store=Store(conn))
    fast = _DelegatingFastPath(inner, Decider(), {"plan": RoleSetting("shadow", 0.8)}, {"plan": spec}, backend="jev-1.13.0")
    fast.run(role="plan", schema=SCHEMA, prompt="go")
    fast.run(role="plan", schema=SCHEMA, prompt="go")
    assert inner.tag_decision is None, "the hook is cleared after each call"
    ledger = _ledger_lines(conn, "r1")
    assert [(row["decision"]["system_one_agreed"], row["decision"]["system_one_backend"]) for row in ledger] == [(True, "jev-1.13.0")] * 2


def test_overlapping_shadow_calls_on_a_shared_runner_each_keep_their_own_tag(fake_claude, tmp_path, conn) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from harness.runners import _DelegatingFastPath
    from runner.system_one import Answer, Noul, RoleSetting, RoleSpec

    class Decider:
        def decide(self, question, state):
            return Answer("noul", "yes", {"yes": 0.9}, 0.9)

    def spec(agrees: bool) -> RoleSpec:
        return RoleSpec(build=lambda req: (Noul("ok?"), {}), render=lambda a: {"ok": True}, agrees=lambda a, r: agrees)

    # Each fake claude waits until both have started, so the two calls overlap for certain.
    starts = tmp_path / "starts"
    starts.mkdir()
    real, _, _ = fake_claude
    slow = tmp_path / "slow-claude"
    slow.write_text(
        f"#!/bin/sh\ntouch {starts}/$$\nn=0\n"
        f"while [ $(ls {starts} | wc -l) -lt 2 ] && [ $n -lt 200 ]; do sleep 0.05; n=$((n+1)); done\n"
        f"exec {real} \"$@\"\n",
        encoding="utf-8",
    )
    slow.chmod(slow.stat().st_mode | stat.S_IXUSR)
    inner = ClaudeCodeRunner(
        PROFILE, claude_bin=str(slow), cwd=tmp_path, runs_dir=tmp_path / "runs", run_id="r1", store=Store(conn)
    )
    settings = {"plan": RoleSetting("shadow", 0.8), "review": RoleSetting("shadow", 0.8)}
    fast = _DelegatingFastPath(inner, Decider(), settings, {"plan": spec(True), "review": spec(False)}, backend="jev-1.13.0")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {role: pool.submit(fast.run, role=role, schema=SCHEMA, prompt="go") for role in ("plan", "review")}
        results = {role: future.result() for role, future in futures.items()}
    assert len(list(starts.iterdir())) == 2
    assert {role: r.decision.system_one_agreed for role, r in results.items()} == {"plan": True, "review": False}
    ledger = _ledger_lines(conn, "r1")
    assert {row["role"]: row["decision"]["system_one_agreed"] for row in ledger} == {"plan": True, "review": False}


def test_the_tag_hook_is_per_thread(fake_claude, tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    runner = runner_for(fake_claude, tmp_path)
    runner.tag_decision = lambda result: None
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(lambda: runner.tag_decision).result() is None
    assert runner.tag_decision is not None


def test_a_raising_tag_hook_records_the_untagged_decision(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)

    def boom(result):
        raise RuntimeError("tagger down")

    runner.tag_decision = boom
    result = runner.run(role="plan", schema=SCHEMA, prompt="go")
    assert runner.calls[-1]["decision"]["system_one_agreed"] is None
    assert result.decision.role == "plan"


def test_a_limit_banner_with_is_error_true_raises_limit_stop(fake_claude, tmp_path) -> None:
    _, _, set_output = fake_claude
    set_output({"is_error": True, "result": "You've hit your session limit · resets 3pm"})
    runner = runner_for(fake_claude, tmp_path)
    with pytest.raises(LimitStop) as exc_info:
        runner.run(role="plan", schema=SCHEMA, prompt="go")
    assert "session limit" in exc_info.value.detail


# ── the builder's scratch worktree ───────────────────────────────────────────


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real one-commit git repository, so worktree operations are real."""
    import subprocess as sp

    root = tmp_path / "target"
    root.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"}
    sp.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    (root / "f.txt").write_text("one\n", encoding="utf-8")
    sp.run(["git", "-C", str(root), "add", "-A"], check=True, env=env)
    sp.run(["git", "-C", str(root), "commit", "-qm", "init"], check=True, env=env)
    return root


def test_a_builder_works_in_a_scratch_worktree_and_sees_it_instead_of_the_repo(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.run(role="build", schema=SCHEMA, prompt=f"edit {repo.resolve()}/f.txt then cd {repo.resolve()}")
    rec = recorded(fake_claude)
    argv = rec["argv"]
    system = argv[argv.index("--system-prompt") + 1]
    assert "scratch checkout" in system and "git add -A && git diff --cached" in system
    assert "VERBATIM" in system, "the patch is transcribed from git, never authored"
    assert "Read files with the Read tool" in system and "`verify:` commands" in system
    added = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"]
    assert len(added) == 1 and "agent-graphs-build-" in added[0], "the scratch is readable, the repo is not granted"
    assert str(repo.resolve()) not in system
    assert rec["stdin"] == f"edit {added[0]}/f.txt then cd {added[0]}"


def test_each_builder_gets_its_own_scratch_and_it_is_removed_afterwards(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    seen = []
    for _ in range(2):
        runner.run(role="build", schema=SCHEMA, prompt="go")
        argv = recorded(fake_claude)["argv"]
        seen.append(next(argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir" and "agent-graphs-build-" in argv[i + 1]))
    assert seen[0] != seen[1], "parallel tasks in one phase must not edit the same tree"
    assert not any(Path(scratch).exists() for scratch in seen)
    listed = subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True).stdout
    assert "agent-graphs-build-" not in listed, "no worktree is left registered"


# ── the patch is computed from the scratch, not recalled ────────────────────


def test_reconcile_patch_trusts_the_scratch_over_the_report() -> None:
    assert reconcile_patch("diff --git a/x\n-a\n+b\n", "diff --git a/y\n-c\n+d\n") == ("diff --git a/y\n-c\n+d\n", None)
    assert reconcile_patch("diff --git a/x\n-a\n+b\n", "") == ("", "patch_outside_scratch")
    assert reconcile_patch("", "") == ("", "patch_empty")
    assert reconcile_patch("same\n", "same\n") == ("same\n", None)


def test_a_successful_build_returns_and_records_the_scratchs_diff_not_the_models(fake_claude, tmp_path, repo) -> None:
    _, _, set_output = fake_claude
    set_output({"is_error": False, "total_cost_usd": 0.01, "num_turns": 1,
                "structured_output": {"summary": "did the thing", "files_touched": ["f.txt"],
                                      "commands_run": [], "patch": "diff --git a/test.txt\n-a\n+b\n"}})
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    out = runner.run(role="build", schema=SCHEMA, prompt="go")
    assert "built.txt" in out["patch"] and "test.txt" not in out["patch"]
    assert out["summary"] == "did the thing" and out["files_touched"] == ["f.txt"]
    assert runner.calls[-1]["files_touched"] == ["built.txt"], "derived from the reconciled patch, not the model's report"
    assert runner.calls[-1]["patch_source"] == "computed"


def _reporting_claude(tmp_path: Path, patch: str) -> Path:
    """A stand-in that edits nothing and reports `patch`, recording its argv and stdin."""
    output = tmp_path / "output.json"
    output.write_text(
        json.dumps({"is_error": False, "total_cost_usd": 0.01, "num_turns": 1, "structured_output": {"patch": patch}}),
        encoding="utf-8",
    )
    helper = tmp_path / "record.py"
    helper.write_text(
        "import json, sys\n"
        f"json.dump({{'argv': sys.argv[1:], 'stdin': sys.stdin.read()}}, open({str(tmp_path / 'record.json')!r}, 'w'))\n",
        encoding="utf-8",
    )
    script = tmp_path / "claude"
    script.write_text(f"#!/bin/sh\npython3 {helper} \"$@\"\ncat {output}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


F_PATCH = "diff --git a/f.txt b/f.txt\n--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-one\n+two\n"


def test_a_clean_scratch_with_an_applicable_reported_patch_is_recovered_and_marked_reported(tmp_path, repo) -> None:
    script = _reporting_claude(tmp_path, F_PATCH)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)
    result = runner.run(role="build", schema=SCHEMA, prompt="go")
    assert "+two" in result["patch"]
    assert runner.calls[-1]["patch_source"] == "reported"
    assert runner.calls[-1]["files_touched"] == ["f.txt"]


def test_a_builder_in_a_scratch_with_the_shared_venv_has_it_first_on_path_and_uv_never_syncs_it(tmp_path, repo) -> None:
    """E1, 2026-11-21: a builder's `uv run pytest` synced the linked venv to its scratch, and once the scratch was gone
    every check on the machine failed its imports."""
    (repo / ".venv" / "bin").mkdir(parents=True)
    script = _reporting_claude(tmp_path, F_PATCH)
    seen = tmp_path / "env.txt"
    script.write_text(script.read_text(encoding="utf-8").replace(
        "#!/bin/sh\n", f'#!/bin/sh\nprintf "%s\\n%s" "$UV_NO_SYNC" "${{PATH%%:*}}" > {seen}\n', 1), encoding="utf-8")
    ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo).run(role="build", schema=SCHEMA, prompt="go")
    no_sync, first = seen.read_text(encoding="utf-8").splitlines()
    assert no_sync == "1"
    assert first == str((repo / ".venv" / "bin").resolve())


def test_run_verify_returns_a_row_per_command_and_names_a_timeout_instead_of_raising(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("runner.claude_scratch._VERIFY_TIMEOUT_S", 0.2)
    rows = _run_verify(tmp_path, ["echo one", "false"])
    assert rows[0] == {"command": "echo one", "output": "one\n(exit 0)", "source": "harness_verify"}
    assert rows[1]["output"].endswith("(exit 1)") and rows[1]["source"] == "harness_verify"
    assert _run_verify(tmp_path, []) == []
    assert _run_verify(tmp_path / "missing", ["echo x"])[0]["output"].startswith("could not start")
    assert _run_verify(tmp_path, ["sleep 5"])[0]["output"] == "timed out after 0.2s"


def test_run_verify_skips_commands_once_the_total_budget_is_spent(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("runner.claude_scratch._VERIFY_TOTAL_S", 0.3)
    rows = _run_verify(tmp_path, ["sleep 5", "echo never"])
    assert rows[0]["output"].startswith("timed out after 0.")
    assert rows[1] == {"command": "echo never", "output": "skipped: the 0.3s verify budget is spent", "source": "harness_verify"}


def test_a_build_with_verify_commands_gets_their_rows_after_the_builders_own_and_others_get_none(fake_claude, tmp_path, repo) -> None:
    _, _, set_output = fake_claude
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    assert runner.verify_by_task == {}
    assert "commands_run" not in runner.run(role="build", schema=SCHEMA, prompt="go", task="t1")
    runner.verify_by_task = {"t2": ["echo other"]}
    assert "commands_run" not in runner.run(role="build", schema=SCHEMA, prompt="go", task="t1")
    set_output({"is_error": False, "total_cost_usd": 0.01, "num_turns": 1,
                "structured_output": {"summary": "s", "commands_run": ["pytest -q"], "patch": ""}})
    runner.verify_by_task = {"t1": ["cat built.txt"]}
    out = runner.run(role="build", schema=SCHEMA, prompt="go", task="t1")
    assert out["commands_run"] == [
        "pytest -q",
        {"command": "cat built.txt", "output": "edited\n(exit 0)", "source": "harness_verify"},
    ]
    assert runner.calls[-1]["commands_run"] == [{"command": "pytest -q", "source": "self_report"}]


def test_a_verify_command_runs_in_the_threads_scratch_and_leaves_nothing_in_it_for_the_next_attempt(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.verify_by_task = {
        "t1": ["cat built.txt", "echo junk > artifact.txt", "echo more >> built.txt", "echo x > staged.txt && git add staged.txt"]
    }
    first = runner.run(role="build", schema=SCHEMA, prompt="go", thread="T-1", task="t1")
    scratch = runner._threads["T-1"]["scratch"]
    assert first["commands_run"][0]["output"] == "edited\n(exit 0)", "verify ran in the thread scratch"
    assert [row["output"] for row in first["commands_run"]][-1].endswith("(exit 0)")
    assert not (scratch / "artifact.txt").exists() and not (scratch / "staged.txt").exists()
    assert (scratch / "built.txt").read_text(encoding="utf-8") == "edited\n"
    second = runner.run(role="build", schema=SCHEMA, prompt="again", thread="T-1", task="t1")
    assert "built.txt" in second["patch"]
    assert not any(name in second["patch"] for name in ("artifact.txt", "staged.txt", "more"))


def test_a_verify_run_is_reported_when_the_scratch_cannot_be_restored(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    runner.verify_by_task = {"t1": ["echo hi"]}
    rows = runner._verify_rows(tmp_path, "t1", "a patch", "some output")
    assert [row["command"] for row in rows] == ["echo hi", "restore scratch"]
    assert "could not be restored" in rows[1]["output"]


def test_a_threaded_transient_retry_verifies_only_the_attempt_that_stands(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    marker = tmp_path / "ran"
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)
    runner.verify_by_task = {"t1": [f"echo ran >> {marker}"]}
    out = runner.run(role="build", schema=SCHEMA, prompt="go", thread="T", task="t1")
    assert out["commands_run"][-1]["command"] == f"echo ran >> {marker}"
    assert marker.read_text(encoding="utf-8") == "ran\n"


def test_a_reported_patch_that_does_not_apply_is_patch_outside_scratch_and_is_not_verified(tmp_path, repo, conn) -> None:
    """A clean scratch with a reported patch that does not apply raises, so no verify command runs."""
    marker = tmp_path / "ran"
    script = _reporting_claude(tmp_path, F_PATCH.replace("-one", "-absent"))
    runner = ClaudeCodeRunner(
        PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo, runs_dir=tmp_path, run_id="r1", store=Store(conn)
    )
    runner.verify_by_task = {"t1": [f"touch {marker}"]}
    with pytest.raises(RunnerError, match="patch_outside_scratch"):
        runner.run(role="build", schema=SCHEMA, prompt="go", task="t1")
    assert [row["ok"] for row in _ledger_lines(conn, "r1")] == [False]
    assert not marker.exists()


def test_apply_reported_patch_applies_a_valid_diff_and_refuses_a_bad_one(repo) -> None:
    assert apply_reported_patch(repo, "not a diff") is False
    assert (repo / "f.txt").read_text() == "one\n"
    assert apply_reported_patch(repo, F_PATCH) is True
    assert (repo / "f.txt").read_text() == "two\n"


def test_redirect_paths_moves_paths_under_the_repo_and_leaves_lookalikes() -> None:
    repo_dir, scratch = Path("/w/run/build"), Path("/tmp/scratch")
    assert redirect_paths("cd /w/run/build && sed x /w/run/build/a.py", repo_dir, scratch) == "cd /tmp/scratch && sed x /tmp/scratch/a.py"
    assert redirect_paths("at /w/run/build.", repo_dir, scratch) == "at /tmp/scratch."
    assert redirect_paths("/w/run/build2/a /x/w/run/build/a", repo_dir, scratch) == "/w/run/build2/a /x/w/run/build/a"
    assert redirect_paths("nothing here", repo_dir, scratch) == "nothing here"


def test_a_reading_role_keeps_the_repo_and_its_prompt_and_gets_no_scratch(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.run(role="review_charter", schema=SCHEMA, prompt=f"read {repo.resolve()}/f.txt")
    rec = recorded(fake_claude)
    argv = rec["argv"]
    assert str(repo.resolve()) in argv and rec["stdin"] == f"read {repo.resolve()}/f.txt"
    assert "agent-graphs-build-" not in " ".join(argv)
    assert "scratch checkout" not in argv[argv.index("--system-prompt") + 1]
    assert "never edit it" in argv[argv.index("--system-prompt") + 1]


def test_without_a_target_repo_there_is_no_scratch(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.run(role="build", schema=SCHEMA, prompt="go")
    assert "agent-graphs-build-" not in " ".join(recorded(fake_claude)["argv"])


def test_a_builder_pointed_at_a_non_repository_fails_loudly(fake_claude, tmp_path) -> None:
    """No git, no computed diff. Say so rather than let it hand-write one."""
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    runner = runner_for(fake_claude, tmp_path, repo_dir=not_a_repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    with pytest.raises(RunnerError, match="scratch worktree"):
        runner.run(role="build", schema=SCHEMA, prompt="go")


# ── cost ceilings, tier overrides, the digest ────────────────────────────────


_TIER_AND_ROLE = {"budget_usd": {"standard": 0.35}, "role_budget_usd": {"build": 0.6}}
_RUNAWAY = {"role_ceiling_usd": {"build": 6.0}}


@pytest.mark.parametrize(
    ("extra", "role", "call", "node_cap", "sent"),
    [
        pytest.param(_TIER_AND_ROLE, "build", {}, None, None, id="role-guide-is-not-sent"),
        pytest.param({}, "plan", {}, None, None, id="no-budget-no-limit"),
        pytest.param(_TIER_AND_ROLE, "build", {"budget_usd": 2.5}, None, None, id="call-budget-is-not-sent"),
        pytest.param({"role_budget_usd": {"build": 0.6}, **_RUNAWAY}, "build", {}, None, "6.0000", id="runaway-backstop-is-sent-not-the-guide"),
        pytest.param(_RUNAWAY, "build", {}, None, "6.0000", id="runaway-backstop-alone-is-sent"),
        pytest.param({"budget_usd": {"standard": 0.35}, **_RUNAWAY}, "plan", {}, None, None, id="tier-guide-is-not-sent"),
        pytest.param(_RUNAWAY, "build", {}, 2.0, "2.0000", id="operator-cap-below-runaway-binds"),
        pytest.param({"budget_usd": {"standard": 0.35}}, "plan", {}, 2.0, "2.0000", id="operator-cap-is-sent-whatever-the-guide"),
    ],
)
def test_the_dollar_ceiling_sent_to_the_cli(fake_claude, tmp_path, extra, role, call, node_cap, sent) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **extra}, claude_bin=str(script), cwd=tmp_path)
    runner.node_cap_usd = node_cap
    runner.run(role=role, schema=SCHEMA, prompt="go", **call)
    argv = recorded(fake_claude)["argv"]
    assert (argv[argv.index("--max-budget-usd") + 1] if "--max-budget-usd" in argv else None) == sent


def test_no_guide_is_ever_in_the_argv_only_the_runaway_backstop(fake_claude, tmp_path) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **_TIER_AND_ROLE, **_RUNAWAY}, claude_bin=str(script), cwd=tmp_path)
    runner.run(role="build", schema=SCHEMA, prompt="go", budget_usd=2.5)
    argv = recorded(fake_claude)["argv"]
    assert argv.count("--max-budget-usd") == 1
    assert argv[argv.index("--max-budget-usd") + 1] == "6.0000"
    assert not {"0.3500", "0.6000", "2.5000"} & set(argv), "the tier, role and call guides are never sent"


@pytest.mark.parametrize(
    ("extra", "spent", "node_cap", "sent"),
    [
        pytest.param({"role_budget_usd": {"build": 0.6}, **_RUNAWAY}, 5.8, None, "0.2000", id="what-is-left-of-the-backstop"),
        pytest.param(_RUNAWAY, 0.0, None, "6.0000", id="a-fresh-session-gets-the-whole-backstop"),
        pytest.param(_RUNAWAY, 6.4, None, "0.0000", id="past-the-backstop-nothing-is-left"),
        pytest.param(_RUNAWAY, 1.0, 2.0, "3.0000", id="node-cap-below-the-backstop-wins"),
        pytest.param(_RUNAWAY, 5.0, 2.0, "1.0000", id="backstop-below-the-node-cap-wins"),
        pytest.param({"role_budget_usd": {"build": 0.6}}, 5.8, None, None, id="no-backstop-sends-nothing"),
    ],
)
def test_the_runaway_backstop_is_sent_as_what_is_left_of_the_session(fake_claude, tmp_path, extra, spent, node_cap, sent) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **extra}, claude_bin=str(script), cwd=tmp_path)
    runner.node_cap_usd = node_cap
    argv = runner._argv(model="sonnet", tier="standard", tools=[], schema=SCHEMA, system="", role="build", spent_usd=spent)
    assert (argv[argv.index("--max-budget-usd") + 1] if "--max-budget-usd" in argv else None) == sent


def test_a_thread_at_its_runaway_backstop_stops_without_calling_the_cli_and_names_it(fake_claude, tmp_path) -> None:
    script, record, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **_RUNAWAY}, claude_bin=str(script), cwd=tmp_path)
    state = runner._thread("T-1", "build")
    state["calls"], state["reported_usd"], state["spent_usd"] = 3, 6.1, 6.1

    with pytest.raises(BudgetStop, match=r"runaway ceiling \$6\.00 reached: the runaway backstop") as stop:
        runner.run(role="build", schema=SCHEMA, prompt="again", thread="T-1", task="t1")
    assert not record.exists()
    assert "error_runaway_ceiling" in stop.value.detail
    assert stop.value.checkpoint_index is not None, "the ceiling is judged as a checkpoint, not refused"
    assert state["runaway_passed"] == 1, "a go resumes past this ceiling"


@pytest.mark.parametrize(
    ("node_cap", "named", "not_named"),
    [
        pytest.param(None, "error_runaway_ceiling", "error_spend_cap", id="the-backstop-binds"),
        pytest.param(2.0, "error_spend_cap", "error_runaway_ceiling", id="the-node-cap-binds"),
    ],
)
def test_a_budget_stop_names_the_limit_that_was_sent(fake_claude, tmp_path, node_cap, named, not_named) -> None:
    script, _, set_output = fake_claude
    set_output({"is_error": True, "subtype": "error_max_budget_usd", "result": None, "total_cost_usd": 6.0})
    runner = ClaudeCodeRunner({**PROFILE, **_RUNAWAY}, claude_bin=str(script), cwd=tmp_path)
    runner.node_cap_usd = node_cap

    with pytest.raises(BudgetStop) as stop:
        runner.run(role="build", schema=SCHEMA, prompt="go")
    assert named in stop.value.detail
    assert not_named not in stop.value.detail
    assert "error_max_budget_usd" not in stop.value.detail
    assert ("runaway backstop" in stop.value.detail) is (node_cap is None)


def test_a_thread_already_past_its_checkpoint_stops_there_without_calling_the_cli(fake_claude, tmp_path) -> None:
    script, record, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, "budget_usd": {"standard": 0.5}}, claude_bin=str(script), cwd=tmp_path)
    state = runner._thread("T-1", "build")
    state["calls"], state["spent_usd"] = 1, 0.6
    with pytest.raises(BudgetStop, match=r"checkpoint \$0\.50 reached") as stop:
        runner.run(role="build", schema=SCHEMA, prompt="again", thread="T-1", checkpoint_fractions=(1.0, 2.0))
    assert not record.exists()
    assert (stop.value.checkpoint_index, state["checkpoint_index"]) == (0, 1)


def _bounds_file(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "bounds.json"
    path.write_text(json.dumps({"generated": "2026-09-16", "db": "stats.db", "rows": rows}), encoding="utf-8")
    return path


_BOUNDS_ROW = {"role": "build", "model": "sonnet", "n": 25, "strict": 0.1, "moderate": 0.2, "liberal": 0.6}


@pytest.mark.parametrize(
    ("bounds", "level", "ceiling", "source", "fractions", "fractions_source"),
    [
        pytest.param({**_BOUNDS_ROW, "checkpoint_fractions": [1.0, 3.0]}, None, 0.2, "bounds:moderate", [1.0, 3.0], "bounds", id="enough-history-with-fractions"),
        pytest.param(_BOUNDS_ROW, None, 0.2, "bounds:moderate", [1.0, 2.0], "default", id="enough-history-no-fractions-field"),
        pytest.param({**_BOUNDS_ROW, "n": 10, "checkpoint_fractions": [1.0, 3.0]}, None, 0.6, "profile", [1.0, 2.0], "default", id="too-little-history"),
        pytest.param("missing", None, 0.6, "profile", [1.0, 2.0], "default", id="path-does-not-resolve"),
        pytest.param(None, None, 0.6, "profile", [1.0, 2.0], "default", id="no-bounds-file"),
        pytest.param(_BOUNDS_ROW, "strict", 0.1, "bounds:strict", [1.0, 2.0], "default", id="strict-level"),
    ],
)
def test_a_bounds_row_sets_the_ceiling_and_the_checkpoint_fractions_or_the_defaults_stand(
    fake_claude, tmp_path, bounds, level, ceiling, source, fractions, fractions_source
) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, "role_budget_usd": {"build": 0.6}}, claude_bin=str(script), cwd=tmp_path)
    if bounds == "missing":
        runner.cost_bounds_path = tmp_path / "missing-bounds.json"
    elif bounds is not None:
        runner.cost_bounds_path = _bounds_file(tmp_path, [bounds])
    if level is not None:
        runner.cost_level = level
    runner.run(role="build", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert "--max-budget-usd" not in argv
    assert f"${ceiling:.2f}" in argv[argv.index("--system-prompt") + 1], "the guide is told to the model"
    call = runner.calls[-1]
    assert (call["ceiling_usd"], call["ceiling_source"]) == (ceiling, source)
    assert (call["checkpoint_fractions"], call["checkpoint_source"]) == (fractions, fractions_source)


def test_a_call_over_its_role_guide_finishes_unkilled_and_is_marked(fake_claude, tmp_path) -> None:
    _, _, set_output = fake_claude
    set_output({"type": "result", "is_error": False, "structured_output": {"ok": True}, "total_cost_usd": 1.5, "num_turns": 9})
    runner = ClaudeCodeRunner(
        {**PROFILE, "role_budget_usd": {"plan": 0.6}}, claude_bin=str(fake_claude[0]), cwd=tmp_path
    )

    result = runner.run(role="plan", schema=SCHEMA, prompt="go")

    argv = recorded(fake_claude)["argv"]
    assert dict(result) == {"ok": True}
    assert "--max-budget-usd" not in argv
    assert "$0.60" in argv[argv.index("--system-prompt") + 1]
    row = runner.calls[-1]
    assert (row["ceiling_usd"], row["cost_usd"], row["over_guide"]) == (0.6, 1.5, True)


def test_a_call_within_its_guide_has_no_over_guide_marker(fake_claude, tmp_path) -> None:
    runner = ClaudeCodeRunner(
        {**PROFILE, "role_budget_usd": {"plan": 0.6}}, claude_bin=str(fake_claude[0]), cwd=tmp_path
    )

    runner.run(role="plan", schema=SCHEMA, prompt="go")

    assert "over_guide" not in runner.calls[-1]


def test_a_resumed_call_is_judged_on_its_own_rise_not_the_session_total(fake_claude, tmp_path) -> None:
    """Session total 1.6 after 1.5 is a 0.1 call: under its 0.6 guide, so not marked over guide."""
    _, _, set_output = fake_claude
    set_output({"type": "result", "is_error": False, "structured_output": {"ok": True}, "total_cost_usd": 1.6, "num_turns": 2})
    runner = ClaudeCodeRunner(
        {**PROFILE, "role_budget_usd": {"plan": 0.6}}, claude_bin=str(fake_claude[0]), cwd=tmp_path
    )
    state = runner._thread("T-1", "plan")
    state["calls"], state["reported_usd"], state["spent_usd"], state["checkpoint_index"] = 1, 1.5, 1.5, 1

    runner.run(role="plan", schema=SCHEMA, prompt="again", thread="T-1", checkpoint_fractions=(1.0, 100.0))

    row = runner.calls[-1]
    assert row["cost_usd"] == pytest.approx(0.1)
    assert "over_guide" not in row


def test_a_threaded_build_finishes_past_its_guide_then_stops_at_its_first_checkpoint_with_its_patch(
    sequenced_claude, tmp_path, repo
) -> None:
    script, set_sequence, calls = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    script.write_text(
        script.read_text().replace("#!/bin/sh\n", "#!/bin/sh\nprintf 'half a change\\n' > half-written.txt\n"),
        encoding="utf-8",
    )
    set_sequence({**OK, "total_cost_usd": 0.6})
    runner = ClaudeCodeRunner({**PROFILE, "role_budget_usd": {"build": 0.5}}, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)

    first = runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T", checkpoint_fractions=(1.0, 2.0))
    with pytest.raises(BudgetStop) as stop:
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T", checkpoint_fractions=(1.0, 2.0))

    argv = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    assert first["ok"] is True
    assert "--max-budget-usd" not in argv
    assert "$0.50" in argv[argv.index("--system-prompt") + 1], "the guide reaches the call"
    assert calls() == 1, "the checkpoint is judged between calls, not by killing one"
    assert stop.value.checkpoint_index == 0
    assert "+half a change" in stop.value.partial_patch


def test_the_scripted_runner_records_the_budget_override() -> None:
    runner = ScriptedRunner({"plan": {"ok": True}})
    runner.run(role="plan", tier="standard", schema=SCHEMA, prompt="go", budget_usd=1.25)
    assert runner.calls[0]["budget_usd"] == 1.25


def test_a_profile_may_reassign_a_roles_tier(fake_claude, tmp_path) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, "tier_overrides": {"scope_epic": "cheap"}}, claude_bin=str(script), cwd=tmp_path)
    runner.run(role="scope_epic", tier="standard", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert argv[argv.index("--model") + 1] == "haiku" and argv[argv.index("--effort") + 1] == "low"
    assert runner.calls[-1]["tier"] == "cheap", "the record says what actually ran"


def test_over_budget_is_named(fake_claude, tmp_path) -> None:
    _, _, set_output = fake_claude
    set_output({"is_error": True, "subtype": "error_max_budget_usd", "result": None})
    runner = runner_for(fake_claude, tmp_path)
    with pytest.raises(RunnerError, match="error_max_budget_usd"):
        runner.run(role="build", schema=SCHEMA, prompt="go")


def test_the_digest_reaches_roles_with_tools_and_nobody_else(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.repo_digest = "2 tracked files\nf.txt (1)"
    runner.run(role="build", schema=SCHEMA, prompt="go")
    system = recorded(fake_claude)["argv"]
    system = system[system.index("--system-prompt") + 1]
    assert "<repo-digest>" in system and "f.txt (1)" in system
    assert "as few turns as you can" in system, "the builder is told why turns cost"
    runner.run(role="handoff", schema=SCHEMA, prompt="go")
    system = recorded(fake_claude)["argv"]
    system = system[system.index("--system-prompt") + 1]
    assert "<repo-digest>" in system, "reading roles with a repo see the map too"
    runner.repo_dir = None
    runner.run(role="handoff", schema=SCHEMA, prompt="go")
    system = recorded(fake_claude)["argv"]
    system = system[system.index("--system-prompt") + 1]
    assert "<repo-digest>" not in system, "no repository, no map"


# ── tracing, paths, ranged reads ─────────────────────────────────────────────


def test_a_trace_dir_switches_to_stream_json_and_keeps_every_event(fake_claude, tmp_path) -> None:
    script, _, set_output = fake_claude
    events = [
        {"type": "system", "subtype": "init"},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "/r/f.py"}}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "39 passed"}]}},
        {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"ok": True},
         "num_turns": 2, "total_cost_usd": 0.02, "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5}},
    ]
    (tmp_path / "output.json").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, trace_dir=tmp_path / "trace")
    out = runner.run(role="build", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert argv[argv.index("--output-format") + 1] == "stream-json" and "--verbose" in argv
    assert dict(out) == {"ok": True}
    trace = tmp_path / "trace" / "build-1.jsonl"
    assert trace.is_file() and len(trace.read_text().splitlines()) == 5
    assert runner.calls[-1]["trace"] == str(trace) and runner.calls[-1]["turns"] == 2
    assert runner.calls[-1]["commands_run"] == [{"command": "pytest -q", "output": "39 passed", "source": "trace"}]
    runner.run(role="build", schema=SCHEMA, prompt="again")
    assert (tmp_path / "trace" / "build-2.jsonl").is_file(), "one file per call, numbered per role"


def _streaming_claude(tmp_path: Path, first: dict, last: dict) -> tuple[Path, Path]:
    """A claude that prints `first`, waits for the gate file, then prints `last` and exits."""
    gate = tmp_path / "gate"
    script = tmp_path / "streaming-claude"
    script.write_text(
        f"#!/bin/sh\necho $$ > {tmp_path / 'claude.pid'}\nprintf '%s\\n' '{json.dumps(first)}'\n"
        f"while [ ! -e {gate} ]; do sleep 0.05; done\nprintf '%s\\n' '{json.dumps(last)}'\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, gate


def test_on_node_sees_started_each_event_in_order_then_finished_and_the_trace_grows_while_the_node_runs(tmp_path) -> None:
    first = {"type": "system", "subtype": "init"}
    last = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"ok": True}, "num_turns": 1}
    script, gate = _streaming_claude(tmp_path, first, last)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, trace_dir=tmp_path / "trace", timeout=30)
    trace = tmp_path / "trace" / "build-1.jsonl"
    seen: list[tuple[str, dict, dict | None]] = []
    partial: list[str] = []

    def on_node(kind, info, event) -> None:
        seen.append((kind, info, event))
        if event == first:
            partial.append(trace.read_text(encoding="utf-8"))
            gate.write_text("go", encoding="utf-8")  # the process is still blocked on this file until now

    runner.on_node = on_node
    out = runner.run(role="build", schema=SCHEMA, prompt="go", task="T-1")

    assert dict(out) == {"ok": True}
    assert [(kind, event) for kind, _, event in seen] == [("started", None), ("event", first), ("event", last), ("finished", None)]
    assert partial == [json.dumps(first) + "\n"], "the trace held the partial stream before the process exited"
    assert {json.dumps(info, sort_keys=True) for _, info, _ in seen} == {
        json.dumps({"role": "build", "attempt": 1, "task": "T-1", "tier": seen[0][1]["tier"], "cwd": str(runner.cwd)}, sort_keys=True)
    }
    assert trace.read_text(encoding="utf-8") == json.dumps(first) + "\n" + json.dumps(last) + "\n"


def test_a_raising_on_node_callback_does_not_fail_the_call(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path, trace_dir=tmp_path / "trace")
    kinds: list[str] = []

    def boom(kind, info, event) -> None:
        kinds.append(kind)
        raise RuntimeError("observer broke")

    runner.on_node = boom
    assert dict(runner.run(role="build", schema=SCHEMA, prompt="go")) == {"ok": True}
    assert kinds == ["started", "event", "finished"]


def test_without_a_trace_dir_on_node_hears_started_and_finished_and_no_events(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    kinds: list[str] = []
    runner.on_node = lambda kind, info, event: kinds.append(kind)
    assert dict(runner.run(role="build", schema=SCHEMA, prompt="go")) == {"ok": True}
    assert kinds == ["started", "finished"]


def test_a_timeout_while_streaming_keeps_the_partial_trace_ends_with_finished_and_kills_the_group(tmp_path) -> None:
    first = {"type": "system", "subtype": "init"}
    script, _gate = _streaming_claude(tmp_path, first, {"type": "result"})  # the gate is never opened: claude hangs
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, trace_dir=tmp_path / "trace", timeout=1)
    kinds: list[str] = []
    runner.on_node = lambda kind, info, event: kinds.append(kind)

    with pytest.raises(RunnerError, match="did not finish within 1s"):
        runner.run(role="build", schema=SCHEMA, prompt="go")

    assert kinds == ["started", "event", "finished"]
    assert (tmp_path / "trace" / "build-1.jsonl").read_text(encoding="utf-8") == json.dumps(first) + "\n"
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "claude.pid").read_text()), 0)


def test_same_role_nodes_running_together_stream_to_their_own_trace_files(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    first = {"type": "system", "subtype": "init"}
    last = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"ok": True}, "num_turns": 1}
    script, gate = _streaming_claude(tmp_path, first, last)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, trace_dir=tmp_path / "trace", timeout=30)
    arrived: list[int] = []

    def on_node(kind, info, event) -> None:
        if event == first:
            arrived.append(1)
            if len(arrived) == 2:  # both nodes are streaming at once before either may finish
                gate.write_text("go", encoding="utf-8")

    runner.on_node = on_node
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: runner.run(role="build", schema=SCHEMA, prompt="go"), range(2)))

    traces = sorted(c["trace"] for c in runner.calls)
    assert traces == [str(tmp_path / "trace" / "build-1.jsonl"), str(tmp_path / "trace" / "build-2.jsonl")]
    for trace in traces:
        assert Path(trace).read_text(encoding="utf-8") == json.dumps(first) + "\n" + json.dumps(last) + "\n"


def test_a_failing_pipe_read_is_a_named_error_not_an_empty_output(fake_claude, tmp_path, monkeypatch) -> None:
    real = os.read

    def failing(fd, n):
        if n == 65536:  # only the runner's own pipe reads ask for this size
            raise OSError(5, "boom")
        return real(fd, n)

    monkeypatch.setattr(os, "read", failing)
    with pytest.raises(RunnerError, match="reading claude's output failed: OSError"):
        runner_for(fake_claude, tmp_path).run(role="plan", schema=SCHEMA, prompt="go")


def test_the_reader_handles_a_pipe_numbered_past_the_select_ceiling() -> None:
    import fcntl
    import resource
    import threading

    from runner.claude_stream import _pump

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard < 1200:
        pytest.skip("the open-file limit cannot be raised past 1024")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1200), hard))
    try:
        read_end, write_end = os.pipe()
        high = fcntl.fcntl(read_end, fcntl.F_DUPFD, 1100)
        os.close(read_end)
        os.write(write_end, b"a\nb")
        os.close(write_end)
        parts: list[str] = []
        with os.fdopen(high, "r") as pipe:
            _pump(pipe, threading.Event(), parts)
        assert high >= 1024 and parts == ["a\n", "b"]
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


# NOT a capture: no recorded stream exists in the repo and none could be made here. Keys follow the
# documented Claude Code system/init message. Replace with a real `--output-format stream-json` line.
INIT = {"type": "system", "subtype": "init", "claude_code_version": "2.0.31", "model": "claude-haiku-4-5-20251001"}
RESULT = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"ok": True}, "num_turns": 1}


def _streamed(tmp_path: Path, fake_claude, events: list[dict], **profile) -> ClaudeCodeRunner:
    script, _, _ = fake_claude
    (tmp_path / "output.json").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return ClaudeCodeRunner({**PROFILE, **profile}, claude_bin=str(script), cwd=tmp_path, trace_dir=tmp_path / "trace")


def test_init_facts_reads_version_and_model_and_gives_none_for_what_is_missing() -> None:
    assert _init_facts(INIT) == ("2.0.31", "claude-haiku-4-5-20251001")
    assert _init_facts({"model": "m"}) == (None, "m")
    assert _init_facts({"claude_code_version": "1"}) == ("1", None)
    assert _init_facts({"model": 3, "claude_code_version": ["x"]}) == (None, None)
    assert _init_facts(None) == (None, None)


def test_the_decision_carries_version_and_model_from_the_init_event(fake_claude, tmp_path) -> None:
    runner = _streamed(tmp_path, fake_claude, [INIT, RESULT])
    out = runner.run(role="build", tier="standard", schema=SCHEMA, prompt="go", thread="T-1", task="t9")
    d = out.decision
    assert (d.claude_code_version, d.model_id) == ("2.0.31", "claude-haiku-4-5-20251001")
    assert (d.role, d.requested_tier, d.chosen_tier, d.reason) == ("build", "standard", "reason", "caller")
    assert (d.ticket_key, d.outcome_key) == ("t9", ""), "the ticket is `task`, as in the ledger's task_id; a thread is not a ticket"
    assert dict(out) == {"ok": True}, "the decision is an attribute, not a key"


def test_parse_version_reads_numbers_and_pre_release_and_refuses_anything_else() -> None:
    assert [_parse_version(t) for t in ("2.1.3", "2.1.3 (Claude Code)", "2.1.0-beta.1")] == [((2, 1, 3), ""), ((2, 1, 3), ""), ((2, 1, 0), "beta.1")]
    assert [_parse_version(t) for t in (None, "", "v2.0.31", "latest", "2.1.3abc")] == [None] * 5


def test_floor_equal_below_above_and_numeric() -> None:
    assert [_version_violations(v, None, "2.9.0") for v in ("2.9.0", "2.8.9", "2.10.0", "2.9.0-rc.1")] == [
        (), ("version_below_floor",), (), ("version_below_floor",)
    ]


def test_pin_mismatch_pads_short_versions_and_counts_a_pre_release() -> None:
    assert [_version_violations(v, "2.1.0", None) for v in ("2.1.0", "2.1", "2.1.1", "2.1.0-beta")] == [
        (), (), ("version_pin_mismatch",), ("version_pin_mismatch",)
    ]


def test_a_missing_version_is_unknown_only_when_a_bound_is_set() -> None:
    assert [_version_violations(None, p, f) for p, f in (("2.0.31", None), (None, "2.0.31"), (None, None))] == [
        ("version_unknown",), ("version_unknown",), ()
    ]


def test_an_unparseable_bound_is_recorded_not_skipped() -> None:
    assert _version_violations("2.0.31", "v2.0.31", None) == ("version_bound_unparseable",)
    assert _version_violations("2.0.31", "2.0.30", "latest") == ("version_bound_unparseable", "version_pin_mismatch")
    assert _version_violations(None, None, "latest") == ("version_bound_unparseable", "version_unknown")


@pytest.mark.parametrize(
    ("bounds", "init", "reason"),
    [
        ({"cli_version_floor": "2.1.0"}, INIT, "caller; version_below_floor"),
        ({"cli_version_pin": "2.0.30"}, INIT, "caller; version_pin_mismatch"),
        ({"cli_version_floor": "2.0.0"}, {"type": "system", "subtype": "init"}, "caller; version_unknown"),
    ],
)
def test_a_version_violation_rides_on_the_reason_and_the_call_still_finishes(fake_claude, tmp_path, bounds, init, reason) -> None:
    out = _streamed(tmp_path, fake_claude, [init, RESULT], **bounds).run(role="build", tier="standard", schema=SCHEMA, prompt="go")
    assert (dict(out), out.decision.reason) == ({"ok": True}, reason)


@pytest.mark.parametrize(
    ("override", "chosen_tier"),
    [pytest.param("cheap", "extract", id="changes-the-tier"), pytest.param("standard", "reason", id="same-tier-asked-for")],
)
def test_a_tier_override_is_reason_override(fake_claude, tmp_path, override, chosen_tier) -> None:
    runner = _streamed(tmp_path, fake_claude, [INIT, RESULT], tier_overrides={"build": override})
    d = runner.run(role="build", tier="standard", schema=SCHEMA, prompt="go").decision
    assert (d.requested_tier, d.chosen_tier, d.reason) == ("standard", chosen_tier, "override")


@pytest.mark.parametrize(
    ("events", "tier", "model_id"),
    [
        pytest.param([{"type": "system", "subtype": "init"}, RESULT], "standard", "sonnet", id="init-event-lacks-the-fields"),
        pytest.param(None, "deep", "opus", id="json-mode-has-no-init-event"),
    ],
)
def test_without_init_facts_the_decision_has_no_version_and_the_resolved_model(fake_claude, tmp_path, events, tier, model_id) -> None:
    runner = runner_for(fake_claude, tmp_path) if events is None else _streamed(tmp_path, fake_claude, events)
    d = runner.run(role="build", tier=tier, schema=SCHEMA, prompt="go").decision
    assert (d.claude_code_version, d.model_id, d.reason) == (None, model_id, "caller")


def test_a_stream_with_no_result_event_is_a_named_failure(fake_claude, tmp_path) -> None:
    script, _, _ = fake_claude
    (tmp_path / "output.json").write_text(json.dumps({"type": "system"}) + "\n", encoding="utf-8")
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, trace_dir=tmp_path / "trace")
    with pytest.raises(RunnerError, match="no result event"):
        runner.run(role="plan", schema=SCHEMA, prompt="go")


def test_without_a_trace_dir_nothing_changes(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    runner.run(role="plan", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert argv[argv.index("--output-format") + 1] == "json" and "--verbose" not in argv
    assert "trace" not in runner.calls[-1]


# ── derived evidence: files_touched, commands_run ────────────────────────────


def _tool_use(tool_id: str, command: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}]}}


def _tool_result(tool_id: str, output: str) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "content": output}]}}


def test_trace_commands_returns_bash_commands_in_call_order_and_nothing_without_bash() -> None:
    trace = [
        _tool_use("t1", "pytest -q"),
        _tool_result("t1", "39 passed"),
        _tool_use("t2", "ruff check ."),
        _tool_result("t2", "All checks passed!"),
    ]
    assert trace_commands(trace) == [
        {"command": "pytest -q", "output": "39 passed", "source": "trace"},
        {"command": "ruff check .", "output": "All checks passed!", "source": "trace"},
    ]
    no_bash = [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/r/f.py"}}]}},
        {"type": "result", "subtype": "success"},
    ]
    assert trace_commands(no_bash) == []


def _use(tool_id: str, name: str, **tool_input: object) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}]}}


def _result(tool_id: str, text: str, is_error: bool) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "is_error": is_error, "content": text}]}}


def test_call_summary_lists_denied_write_and_bash_calls_in_call_order() -> None:
    long_command = "echo start\n" + "x" * 400
    events = [
        _use("w", "Write", file_path="/r/out.txt", content="hi"),
        _use("b", "Bash", command=long_command),
        _use("f", "Bash", command="false"),
        _use("ok", "Read", file_path="/r/f.py"),
        _result("b", "Permission to run this command was denied. " + "y" * 400, True),
        _result("w", "Claude requested permissions to write to /r/out.txt, but you haven't granted it yet.", True),
        _result("f", "Exit code 1\nboom", True),
        _result("ok", "contents", False),
    ]
    before = copy.deepcopy(events)
    denied = call_summary(events)["denied"]
    assert denied == [
        {"tool": "Write", "target": "/r/out.txt", "message": "Claude requested permissions to write to /r/out.txt, but you haven't granted it yet."},
        {"tool": "Bash", "target": long_command[:300], "message": ("Permission to run this command was denied. " + "y" * 400)[:300]},
    ]
    assert len(denied[1]["target"]) == 300
    assert events == before


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        pytest.param(
            [
                {"type": "system", "subtype": "init"},
                _use("a", "Read", file_path="/r/pkg/f.py"),
                _use("b", "Read", file_path="/r/pkg/g.py", limit=40),
                _use("c", "Bash", command="pytest -q"),
                {"type": "result", "subtype": "success", "is_error": False},
            ],
            {"tool_uses": {"Read": 2, "Bash": 1}, "reads": {"f.py": 1, "g.py": 1}, "whole_file_reads": 1, "result": "success", "is_error": False, "denied": []},
            id="counts-tools-reads-and-takes-the-result-flags",
        ),
        pytest.param([], {"tool_uses": {}, "reads": {}, "whole_file_reads": 0, "result": None, "is_error": False, "denied": []}, id="empty-stream"),
    ],
)
def test_call_summary_counts_tools_and_reads(events, expected) -> None:
    assert call_summary(events) == expected


def test_self_reported_commands_tags_the_models_own_list_and_nothing_when_none() -> None:
    assert self_reported_commands({"commands_run": ["pytest -q", "ruff check ."]}) == [
        {"command": "pytest -q", "source": "self_report"},
        {"command": "ruff check .", "source": "self_report"},
    ]
    assert self_reported_commands({}) == []


_PLUS_MINUS = (
    "diff --git a/runner/x.py b/runner/x.py\n--- a/runner/x.py\n+++ b/runner/x.py\n@@ -1 +1 @@\n-old\n+new\n"
    "diff --git a/tests/y.py b/tests/y.py\n--- a/tests/y.py\n+++ b/tests/y.py\n@@ -1 +1 @@\n-old\n+new\n"
)
_DELETED = (
    "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n"
    "diff --git a/b.py b/b.py\ndeleted file mode 100644\n--- a/b.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
)
# `git -c diff.mnemonicPrefix=true diff` headers read `c/... i/...`, not `a/... b/...`.
_MNEMONIC = "diff --git c/built.txt i/built.txt\n--- /dev/null\n+++ i/built.txt\n@@ -0,0 +1 @@\n+edited\n"


@pytest.mark.parametrize(
    ("patch", "files"),
    [
        pytest.param(_PLUS_MINUS, ["runner/x.py", "tests/y.py"], id="plus-and-minus-headers"),
        pytest.param("", [], id="no-patch"),
        pytest.param(_DELETED, ["a.py", "b.py"], id="deleted-file-by-its-minus-header"),
        pytest.param(_MNEMONIC, ["built.txt"], id="mnemonic-prefixes"),
    ],
)
def test_files_touched_from_patch(patch, files) -> None:
    assert files_touched_from_patch(patch) == files


# ── the per-call ledger ──────────────────────────────────────────────────────


def _ledger_lines(conn, run_id: str) -> list[dict]:
    """The run's calls as the store holds them, shaped like the file ledger's rows were."""
    return [
        {
            **(r["detail_json"] or {}),
            "id": r["call_id"],
            "model": r["model_alias"],
            "ok": bool(r["ok"]),
            "role": r["role"],
            "cost_usd": r["cost_usd"],
            "decision": r["decision_json"],
        }
        for r in store_calls(conn, run_id)
    ]


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        pytest.param({"is_error": True, "result": "Not logged in · Please run /login"}, "Not logged in", id="runner-error"),
        pytest.param({"is_error": False, "structured_output": [1, 2, 3]}, "expected an object", id="non-object-answer"),
        pytest.param({"is_error": False, "structured_output": None, "result": "I could not decide."}, "not JSON", id="prose-without-structured-output"),
    ],
)
def test_a_failed_call_still_records_a_row_before_raising(fake_claude, tmp_path, conn, payload, match) -> None:
    _, _, set_output = fake_claude
    set_output(payload)
    runner = runner_for(fake_claude, tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))
    with pytest.raises(RunnerError, match=match):
        runner.run(role="plan", schema=SCHEMA, prompt="go")
    assert [row["ok"] for row in _ledger_lines(conn, "r1")] == [False]


def test_each_call_records_one_row_and_writes_no_calls_file(fake_claude, tmp_path, conn) -> None:
    runner = runner_for(fake_claude, tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))
    runner.run(role="plan", schema=SCHEMA, prompt="go")
    (row,) = _ledger_lines(conn, "r1")
    assert row["ok"] is True
    assert row["role"] == runner.calls[-1]["role"] and row["cost_usd"] == runner.calls[-1]["cost_usd"]
    runner.run(role="plan", schema=SCHEMA, prompt="again")
    assert len(_ledger_lines(conn, "r1")) == 2
    assert not list(tmp_path.glob("*.calls.jsonl"))


def test_the_trace_file_exists_after_the_call_for_the_live_views(fake_claude, tmp_path, conn) -> None:
    """The CLI compacts trace files only at run end; until then `cox runs top` and `detail` read them."""
    runner = runner_for(fake_claude, tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn), trace_dir=tmp_path / "trace")
    runner.run(role="plan", schema=SCHEMA, prompt="go")
    (row,) = _ledger_lines(conn, "r1")
    assert Path(row["trace"]).is_file() and Path(row["trace"]).parent == tmp_path / "trace"


def test_a_failing_store_write_logs_an_error_naming_the_call(fake_claude, tmp_path, caplog) -> None:
    class Boom:
        def record_call(self, *args, **kwargs):
            raise RuntimeError("disk full")

    runner = runner_for(fake_claude, tmp_path, runs_dir=tmp_path, run_id="r1", store=Boom())
    with caplog.at_level("ERROR"):
        runner.run(role="plan", schema=SCHEMA, prompt="go")
    (record,) = [r for r in caplog.records if "store write failed" in r.getMessage()]
    assert record.levelname == "ERROR" and runner.calls[-1]["id"] in record.getMessage()


def test_without_runs_dir_or_run_id_nothing_is_written(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    runner.run(role="plan", schema=SCHEMA, prompt="go")
    assert not list(tmp_path.glob("*.calls.jsonl"))


def test_nodes_are_told_to_use_absolute_paths_and_ranged_reads(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    system = argv[argv.index("--system-prompt") + 1]
    assert f"ABSOLUTE paths under {repo.resolve()}" in system
    assert "offset and limit" in system and "300" in system
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.run(role="build", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    system = argv[argv.index("--system-prompt") + 1]
    scratch = next(argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir" and "agent-graphs-build-" in argv[i + 1])
    assert f"ABSOLUTE paths under {scratch}" in system, "the builder's paths point at its scratch, not the shared tree"


def test_the_builder_is_handed_the_projects_check_commands_verbatim(fake_claude, tmp_path, repo) -> None:
    """Traced builds spent a third of their turns discovering how to run the tests."""
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.check_commands = ["pytest -q", "ruff check ."]
    runner.run(role="build", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    system = argv[argv.index("--system-prompt") + 1]
    assert "exactly: `pytest -q; ruff check .`" in system
    assert "wasted turn" in system
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert "exactly: `pytest" not in argv[argv.index("--system-prompt") + 1], "only the builder runs anything"


def _system_of(fake_claude) -> str:
    argv = recorded(fake_claude)["argv"]
    return argv[argv.index("--system-prompt") + 1]


def test_a_reviewer_is_told_which_commands_the_builder_could_run(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.check_commands = ["pytest -q", "ruff check ."]
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    system = _system_of(fake_claude)
    assert "could run only these shell commands" in system
    assert "`python -m pytest`" in system


def test_the_handoff_is_told_which_commands_the_builder_could_run(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.check_commands = ["pytest -q", "ruff check ."]
    runner.run(role="handoff", schema=SCHEMA, prompt="go")
    assert "could run only these shell commands" in _system_of(fake_claude)


def test_permitted_prefixes_drop_the_bash_wrapping(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.check_commands = ["pytest -q", "ruff check ."]
    assert runner.permitted_prefixes() == [
        "pytest",
        "ruff",
        "python -m pytest",
        "python3 -m pytest",
        "python -m ruff",
        "python3 -m ruff",
        "uv run pytest",
        "uv run --frozen pytest",
        "uv run ruff",
        "uv run --frozen ruff",
        "git status",
        "git diff",
        "git add",
    ]


def test_a_reviewer_of_a_project_with_no_checks_is_told_nothing_about_commands(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.check_commands = []
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    assert "could run only these shell commands" not in _system_of(fake_claude)


def test_a_non_review_role_is_not_told_the_builders_commands(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.check_commands = ["pytest -q", "ruff check ."]
    runner.run(role="plan", schema=SCHEMA, prompt="go")
    assert "could run only these shell commands" not in _system_of(fake_claude)


def test_the_builder_is_told_to_run_every_check_and_may_run_the_lint_command(fake_claude, tmp_path, repo) -> None:
    """A lint error the builder never ran fails after review and costs a rerun (B023, 2026-09-23)."""
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.check_commands = ["pytest -q", "ruff check ."]
    runner.run(role="build", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    system = argv[argv.index("--system-prompt") + 1]
    assert "Run every one of them before you produce the diff, a lint command as much as the tests" in system
    allowed = argv[argv.index("--allowedTools") + 1 : argv.index("--tools")]
    assert "Bash(ruff:*)" in allowed, "the sentence is worthless unless the sandbox lets the lint command run"
    runner.check_commands = []
    runner.run(role="build", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert "a lint command as much as the tests" not in argv[argv.index("--system-prompt") + 1], "no checks, nothing to run"


def test_bash_is_pre_approved_for_the_checks_and_git_and_nothing_else(fake_claude, tmp_path, repo) -> None:
    """acceptEdits never covered Bash: seven epics of builds never ran a test."""
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.check_commands = ["pytest -q", "ruff check ."]
    runner.run(role="build", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    i = argv.index("--allowedTools")
    allowed = argv[i + 1 : argv.index("--tools")]
    scratch = _scratch_in(argv[argv.index("--system-prompt") + 1])
    assert allowed == [
        "Bash(pytest:*)",
        "Bash(ruff:*)",
        "Bash(python -m pytest:*)",
        "Bash(python3 -m pytest:*)",
        "Bash(python -m ruff:*)",
        "Bash(python3 -m ruff:*)",
        "Bash(uv run pytest:*)",
        "Bash(uv run --frozen pytest:*)",
        "Bash(uv run ruff:*)",
        "Bash(uv run --frozen ruff:*)",
        "Bash(git status:*)",
        "Bash(git diff:*)",
        "Bash(git add:*)",
        f"Bash(git -C {scratch} status:*)",
        f"Bash(git -C {scratch} diff:*)",
        f"Bash(git -C {scratch} add:*)",
    ]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits", "edits are still accepted up front"


def test_no_bash_no_allowlist(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.check_commands = ["pytest -q"]
    runner.run(role="build", schema=SCHEMA, prompt="go")  # PROFILE grants build Read/Grep/Glob only
    assert "--allowedTools" not in recorded(fake_claude)["argv"]


# ── threads: one session and one scratch across plan, build and retry ────────


def _add_dirs(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"]


def test_a_thread_is_one_session_resumed_and_one_scratch_kept(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.run(role="plan", schema=SCHEMA, prompt="plan it", thread="T-1")
    first = recorded(fake_claude)["argv"]
    assert "--no-session-persistence" not in first, "a thread persists so it can be resumed"
    sid = first[first.index("--session-id") + 1]
    scratch = next(d for d in _add_dirs(first) if "agent-graphs-build-" in d)
    assert Path(scratch).is_dir(), "the scratch outlives the call"
    system = first[first.index("--system-prompt") + 1]
    assert "your own checkout" in system and "scratch checkout" not in system, "the planner reads; it does not patch"

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T-1")
    second = recorded(fake_claude)["argv"]
    assert second[second.index("--resume") + 1] == sid and "--session-id" not in second
    assert scratch in _add_dirs(second), "the builder edits the tree the planner read"
    assert "scratch checkout" in second[second.index("--system-prompt") + 1]

    runner.run(role="build", schema=SCHEMA, prompt="retry", thread="T-1")
    third = recorded(fake_claude)["argv"]
    assert third[third.index("--resume") + 1] == sid and scratch in _add_dirs(third)

    runner.close()
    assert not Path(scratch).exists(), "closed threads leave nothing behind"


def test_threads_never_share_a_session_or_a_tree(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.run(role="plan", schema=SCHEMA, prompt="a", thread="T-A")
    a = recorded(fake_claude)["argv"]
    runner.run(role="plan", schema=SCHEMA, prompt="b", thread="T-B")
    b = recorded(fake_claude)["argv"]
    assert a[a.index("--session-id") + 1] != b[b.index("--session-id") + 1]
    assert set(_add_dirs(a)) != set(_add_dirs(b))
    runner.close()


def test_a_call_without_a_thread_is_unchanged(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.run(role="review_charter", schema=SCHEMA, prompt="go")
    argv = recorded(fake_claude)["argv"]
    assert "--no-session-persistence" in argv and "--session-id" not in argv and "--resume" not in argv


# ── one retry, for an error about the call rather than about the work ───────

SAFEGUARD = {
    "type": "result",
    "is_error": True,
    "subtype": "[reasoning_extraction]",
    "result": "Opus 5's safeguards flagged this message",
    "num_turns": 1,
}
REFUSED = {
    "type": "result",
    "is_error": True,
    "subtype": "error_max_budget_usd",
    "result": "the session reached its budget ceiling",
    "num_turns": 24,
    "total_cost_usd": 0.97,
}
OK = {"type": "result", "is_error": False, "structured_output": {"ok": True}, "total_cost_usd": 0.02, "num_turns": 3}
STRUCTURED_OUTPUT_ERROR = {
    "type": "result",
    "is_error": True,
    "subtype": "error_max_structured_output_retries",
    "result": "Failed to provide valid structured output after 5 attempts: the response could not be parsed as JSON",
    "num_turns": 5,
}


@pytest.fixture
def sequenced_claude(tmp_path: Path):
    """A stand-in that answers differently on each call.

    Returns (bin_path, set_sequence, calls). The last entry repeats, so a test
    only has to script the answers it cares about. Every call's argv is also
    appended, one line per call, to `tmp_path / "argvs.txt"` — the same idea as
    `recorded(fake_claude)`, kept out of the returned tuple so the existing
    unpacking here is unchanged.
    """
    outputs = tmp_path / "outputs.json"
    counter = tmp_path / "calls"
    argv_log = tmp_path / "argvs.jsonl"
    helper = tmp_path / "sequence.py"
    helper.write_text(
        "import json, pathlib\n"
        f"c = pathlib.Path({str(counter)!r}); n = int(c.read_text() or 0) if c.exists() else 0\n"
        "c.write_text(str(n + 1))\n"
        "if pathlib.Path('.git').exists():\n"
        "    pathlib.Path('built.txt').write_text('edited\\n')\n"
        f"outs = json.load(open({str(outputs)!r}))\n"
        "print(json.dumps(outs[min(n, len(outs) - 1)]))\n",
        encoding="utf-8",
    )
    # A system prompt carries newlines, so a shell `echo "$@"` would split one
    # call across several lines. A tiny helper writes one JSON array per call
    # instead — the same move `record.py` above makes for `fake_claude`.
    argv_helper = tmp_path / "record_argv.py"
    argv_helper.write_text(
        "import json, sys\n"
        f"open({str(argv_log)!r}, 'a').write(json.dumps(sys.argv[1:]) + chr(10))\n",
        encoding="utf-8",
    )
    script = tmp_path / "claude"
    script.write_text(
        f"#!/bin/sh\npython3 {argv_helper} \"$@\"\ncat >/dev/null\npython3 {helper}\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def set_sequence(*payloads) -> None:
        outputs.write_text(json.dumps(list(payloads)), encoding="utf-8")

    def calls() -> int:
        return int(counter.read_text()) if counter.exists() else 0

    set_sequence(OK)
    return script, set_sequence, calls


def test_a_safeguard_error_is_retried_once_and_the_node_returns(sequenced_claude, tmp_path) -> None:
    """It hit arbitrate in two runs and quarantined a finished task each time."""
    script, set_sequence, calls = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    assert dict(runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")) == {"ok": True}
    assert calls() == 2, "asked twice, not more"
    assert len(runner.calls) == 1, "the failed attempt is not billed as a node result"


def test_a_safeguard_error_twice_is_still_a_failure(sequenced_claude, tmp_path) -> None:
    """One retry, never a loop. A budget disappears in loops like that."""
    script, set_sequence, calls = sequenced_claude
    set_sequence(SAFEGUARD)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    with pytest.raises(RunnerError, match="safeguards flagged"):
        runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")
    assert calls() == 2


def test_is_safeguard_refusal_matches_the_literal_refusal_text_but_not_an_ordinary_error() -> None:
    assert is_safeguard_refusal(SAFEGUARD) is True
    assert is_safeguard_refusal(REFUSED) is False


def test_alt_model_for_returns_the_next_binding_or_falls_back_to_the_same_model() -> None:
    tiers = {"standard": ["sonnet", "opus"], "cheap": "haiku"}
    assert _alt_model_for(tiers, "standard", "sonnet") == "opus"
    assert _alt_model_for(tiers, "standard", "opus") == "sonnet"
    assert _alt_model_for(tiers, "cheap", "haiku") == "haiku"


def test_a_safeguard_refusal_retries_once_on_the_alternate_model(sequenced_claude, tmp_path, conn) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    profile = {**PROFILE, "tiers": {**PROFILE["tiers"], "standard": ["sonnet", "opus"]}}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))

    assert dict(runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")) == {"ok": True}
    rows = _ledger_lines(conn, "r1")
    assert len(rows) == 2
    assert rows[1]["retry_of"] == rows[0]["id"]
    assert rows[1]["reason"] == "safeguard_refusal"
    assert rows[1]["model"] == "opus"


def test_a_structured_output_error_retries_once_on_the_alternate_model(sequenced_claude, tmp_path, conn) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(STRUCTURED_OUTPUT_ERROR, OK)
    profile = {**PROFILE, "tiers": {**PROFILE["tiers"], "standard": ["sonnet", "opus"]}}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))

    assert dict(runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")) == {"ok": True}
    rows = _ledger_lines(conn, "r1")
    assert len(rows) == 2
    assert rows[1]["retry_of"] == rows[0]["id"]
    assert rows[1]["reason"] == "structured_output"
    assert rows[1]["model"] == "opus"


def test_a_safeguard_refusal_that_recurs_on_the_alternate_model_propagates_the_original_error(
    sequenced_claude, tmp_path, conn
) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD, SAFEGUARD)
    profile = {**PROFILE, "tiers": {**PROFILE["tiers"], "standard": ["sonnet", "opus"]}}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))

    with pytest.raises(RunnerError, match="safeguards flagged"):
        runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")
    rows = _ledger_lines(conn, "r1")
    assert len(rows) == 2
    assert rows[1]["retry_of"] == rows[0]["id"]
    assert rows[1]["model"] == "opus"


COLLISION = {
    "type": "result",
    "is_error": True,
    "subtype": "success",
    "result": "API Error: Failed to refresh OAuth token",
    "num_turns": 1,
}


def _jitter_runner(script, tmp_path):
    """A runner whose sleep and uniform are recorded, so no test waits."""
    slept: list[float] = []
    bounds: list[tuple[float, float]] = []

    def uniform(lo: float, hi: float) -> float:
        bounds.append((lo, hi))
        return 17.5

    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, sleep=slept.append, uniform=uniform)
    return runner, slept, bounds


def test_an_oauth_refresh_collision_sleeps_the_jittered_interval_then_retries_once(sequenced_claude, tmp_path) -> None:
    script, set_sequence, calls = sequenced_claude
    set_sequence(COLLISION, OK)
    runner, slept, bounds = _jitter_runner(script, tmp_path)

    assert dict(runner.run(role="build", schema=SCHEMA, prompt="build it")) == {"ok": True}
    assert calls() == 2
    assert slept == [17.5]
    assert bounds == [(10, 40)]


def test_an_oauth_refresh_collision_twice_propagates_after_one_sleep(sequenced_claude, tmp_path) -> None:
    script, set_sequence, calls = sequenced_claude
    set_sequence(COLLISION)
    runner, slept, _ = _jitter_runner(script, tmp_path)

    with pytest.raises(RunnerError, match="Failed to refresh OAuth token"):
        runner.run(role="build", schema=SCHEMA, prompt="build it")
    assert calls() == 2
    assert slept == [17.5]


def test_a_different_transient_error_retries_with_no_sleep(sequenced_claude, tmp_path) -> None:
    script, set_sequence, calls = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    runner, slept, _ = _jitter_runner(script, tmp_path)

    assert dict(runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")) == {"ok": True}
    assert calls() == 2
    assert slept == []


def test_an_error_about_the_work_is_not_retried(sequenced_claude, tmp_path) -> None:
    """A budget stop is a real answer about a real session; asking again spends again."""
    script, set_sequence, calls = sequenced_claude
    set_sequence(REFUSED, OK)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    with pytest.raises(RunnerError, match="error_max_budget_usd"):
        runner.run(role="build", schema=SCHEMA, prompt="build it")
    assert calls() == 1


def test_a_budget_stop_on_a_thread_carries_the_session_and_spend(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    with pytest.raises(BudgetStop) as exc_info:
        runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    argv = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    stop = exc_info.value
    assert stop.role == "build"
    assert stop.session == argv[argv.index("--session-id") + 1]
    assert stop.spent_usd == 0.97
    assert isinstance(stop, RunnerError)
    assert stop.checkpoint_index is None, "PROFILE sets no guide, so the (1.0, 2.0) default has no target to cross"
    assert stop.num_turns == 24


def test_checkpoint_fractions_stop_the_session_in_order_between_calls(sequenced_claude, tmp_path) -> None:
    script, set_sequence, calls = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence({**OK, "total_cost_usd": 0.5}, {**OK, "total_cost_usd": 1.0}, {**OK, "total_cost_usd": 1.2})
    runner = ClaudeCodeRunner({**PROFILE, "budget_usd": {"standard": 0.5}}, claude_bin=str(script), cwd=tmp_path)

    def run() -> None:
        runner.run(role="build", schema=SCHEMA, prompt="build", thread="T", checkpoint_fractions=(1.0, 2.0))

    run()
    with pytest.raises(BudgetStop, match=r"checkpoint \$0\.50 reached") as first:
        run()
    run()
    with pytest.raises(BudgetStop, match=r"checkpoint \$1\.00 reached") as second:
        run()
    run()

    assert (first.value.checkpoint_index, second.value.checkpoint_index) == (0, 1)
    assert calls() == 3, "past the last checkpoint the session runs on"
    assert all("--max-budget-usd" not in json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines())


def test_a_node_cap_below_the_checkpoint_bounds_it_and_is_named_as_the_cause(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence({**REFUSED, "total_cost_usd": 2.0})
    runner = ClaudeCodeRunner({**PROFILE, "budget_usd": {"standard": 3.0}}, claude_bin=str(script), cwd=tmp_path)
    runner.node_cap_usd = 2.0

    with pytest.raises(BudgetStop) as stop:
        runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T", checkpoint_fractions=(1.0, 2.0))

    argv = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    assert argv[argv.index("--max-budget-usd") + 1] == "2.0000", "the 2.00 cap, not 1.0x the 3.00 guide"
    assert "error_spend_cap" in stop.value.detail
    assert stop.value.checkpoint_index is None, "a cap stop crossed no checkpoint"


_GUIDE_ROW = {"role": "build", "model": "sonnet", "strict": 0.5, "moderate": 0.5, "liberal": 0.5}


@pytest.mark.parametrize(("rows", "second_target"), [
    ([{**_GUIDE_ROW, "n": 25, "checkpoint_fractions": [1.0, 3.0]}], "1.50"),
    ([{**_GUIDE_ROW, "n": 10, "checkpoint_fractions": [1.0, 3.0]}], "1.00"),
    ([{**_GUIDE_ROW, "n": 25}], "1.00"),
    (None, "1.00"),
])
def test_the_resolved_fractions_set_each_checkpoint_on_the_session(sequenced_claude, tmp_path, rows, second_target) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence({**OK, "total_cost_usd": 0.5}, {**OK, "total_cost_usd": 2.0})
    runner = ClaudeCodeRunner({**PROFILE, "budget_usd": {"standard": 0.5}}, claude_bin=str(script), cwd=tmp_path)
    runner.cost_bounds_path = _bounds_file(tmp_path, rows) if rows is not None else None

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    with pytest.raises(BudgetStop, match=r"checkpoint \$0\.50 reached") as first:
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T")
    runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T")
    with pytest.raises(BudgetStop, match=rf"checkpoint \${re.escape(second_target)} reached") as second:
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T")

    assert (first.value.checkpoint_index, second.value.checkpoint_index) == (0, 1)


def test_a_callers_own_fractions_are_recorded_as_the_caller_s(fake_claude, tmp_path) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)
    runner.run(role="build", schema=SCHEMA, prompt="go", checkpoint_fractions=(1.0,))
    assert (runner.calls[-1]["checkpoint_fractions"], runner.calls[-1]["checkpoint_source"]) == ([1.0], "caller")


def test_a_budget_stop_without_a_thread_has_no_session(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    with pytest.raises(BudgetStop) as exc_info:
        runner.run(role="build", schema=SCHEMA, prompt="build it")
    assert exc_info.value.session is None


def test_a_budget_stop_governed_by_the_node_cap_is_error_spend_cap_with_both_numbers(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner({**PROFILE, "budget_usd": {"standard": 2.0}}, claude_bin=str(script), cwd=tmp_path)
    runner.node_cap_usd = 0.5

    with pytest.raises(BudgetStop) as exc_info:
        runner.run(role="build", schema=SCHEMA, prompt="build it")
    assert "error_spend_cap" in exc_info.value.detail
    assert "0.5000" in exc_info.value.detail and "2.0000" in exc_info.value.detail


def test_a_budget_stop_with_the_cap_above_the_guide_is_still_error_spend_cap(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner({**PROFILE, "budget_usd": {"standard": 0.5}}, claude_bin=str(script), cwd=tmp_path)
    runner.node_cap_usd = 2.0

    with pytest.raises(BudgetStop) as exc_info:
        runner.run(role="build", schema=SCHEMA, prompt="build it")
    argv = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    assert argv[argv.index("--max-budget-usd") + 1] == "2.0000", "the cap is the only limit sent, not the 0.5 guide"
    assert "error_spend_cap" in exc_info.value.detail
    assert "error_max_budget_usd" not in exc_info.value.detail


def test_a_threaded_budget_stop_keeps_the_thread_for_a_resume(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(OK, REFUSED, OK)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    with pytest.raises(BudgetStop):
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T")

    assert "T" in runner._threads, "the stopped session is not discarded"
    assert runner._threads["T"]["calls"] == 1, "the failed call never advanced the counter"
    assert runner._threads["T"]["spent_usd"] == 0.97
    assert Path(runner._threads["T"]["scratch"]).is_dir(), "the half-written tree is kept"

    runner.run(role="build", schema=SCHEMA, prompt="retry", thread="T")
    calls_argv = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]
    sid = calls_argv[0][calls_argv[0].index("--session-id") + 1]
    third = calls_argv[2]
    assert third[third.index("--resume") + 1] == sid, "the next call resumes the same session"


def test_a_resumed_thread_sends_spent_plus_the_node_cap_and_never_the_guide(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(OK, REFUSED, OK)
    profile = {**PROFILE, "budget_usd": {"standard": 1.0}}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T", checkpoint_fractions=PLAIN_SLICE)
    with pytest.raises(BudgetStop):
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T", checkpoint_fractions=PLAIN_SLICE)
    runner.node_cap_usd = 1.0
    runner.run(role="build", schema=SCHEMA, prompt="retry", thread="T", checkpoint_fractions=PLAIN_SLICE)

    argvs = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]
    assert all("--max-budget-usd" not in argv for argv in argvs[:2]), "a guide is never sent"
    assert argvs[2][argvs[2].index("--max-budget-usd") + 1] == "1.9700", "0.97 spent plus the 1.00 node cap"


def test_an_explicit_budget_on_the_resume_is_a_guide_and_is_not_sent(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(OK, REFUSED, OK)
    profile = {**PROFILE, "budget_usd": {"standard": 1.0}}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T", checkpoint_fractions=PLAIN_SLICE)
    with pytest.raises(BudgetStop):
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T", checkpoint_fractions=PLAIN_SLICE)
    runner.run(role="build", schema=SCHEMA, prompt="retry", thread="T", budget_usd=2.5, checkpoint_fractions=PLAIN_SLICE)

    third = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[2])
    assert "--max-budget-usd" not in third
    assert "$2.50" in third[third.index("--system-prompt") + 1], "the override is the guide the model is told"


def test_next_spent_is_the_reported_session_total() -> None:
    assert next_spent(0.97) == 0.97


def test_a_first_call_costs_what_it_reported() -> None:
    assert call_cost(0.0, 0.268, False) == 0.268


def test_a_resumed_call_costs_the_rise_in_the_session_total() -> None:
    assert call_cost(0.268, 0.361, True) == pytest.approx(0.093)


def test_a_resumed_call_whose_total_fell_costs_what_it_reported() -> None:
    assert call_cost(1.56, 0.67, True) == 0.67


def test_a_resumed_thread_records_the_rise_and_budgets_on_the_session_total(sequenced_claude, tmp_path, conn) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    first, second = ({**OK, "total_cost_usd": usd} for usd in (0.30, 0.45))
    set_sequence(first, second)
    profile = {**PROFILE, "budget_usd": {"standard": 1.0}}
    runner = ClaudeCodeRunner(
        profile, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn)
    )
    runner.node_cap_usd = 1.0

    for prompt in ("build it", "build more", "build again"):
        runner.run(role="build", schema=SCHEMA, prompt=prompt, thread="T", checkpoint_fractions=PLAIN_SLICE)

    assert [c["cost_usd"] for c in runner.calls[:2]] == [0.30, pytest.approx(0.15)]
    assert [r["cost_usd"] for r in _ledger_lines(conn, "r1")[:2]] == [0.30, pytest.approx(0.15)]
    third = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[2])
    assert third[third.index("--max-budget-usd") + 1] == "1.4500", "0.45 session total plus the 1.00 node cap"


def test_a_resumed_budget_stop_ledgers_the_rise_not_the_session_total(sequenced_claude, tmp_path, conn) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence({**OK, "total_cost_usd": 0.30}, {**REFUSED, "total_cost_usd": 0.45})
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    with pytest.raises(BudgetStop):
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T")

    assert [r["cost_usd"] for r in _ledger_lines(conn, "r1")] == [0.30, pytest.approx(0.15)]


def test_a_resumed_thread_whose_total_fell_records_the_figure_itself(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence({**OK, "total_cost_usd": 0.30}, {**OK, "total_cost_usd": 0.10})
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T")

    assert [c["cost_usd"] for c in runner.calls] == [0.30, 0.10]


def test_a_failed_attempt_does_not_move_the_baseline_the_next_success_is_priced_against(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence({**OK, "total_cost_usd": 0.30}, {**SAFEGUARD, "total_cost_usd": 0.0}, {**OK, "total_cost_usd": 0.45})
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T")

    assert [c["cost_usd"] for c in runner.calls] == [0.30, pytest.approx(0.15)]
    assert runner._threads["T"]["reported_usd"] == 0.45


def test_a_resumed_success_without_a_total_keeps_the_session_total(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    untotalled = {k: v for k, v in OK.items() if k != "total_cost_usd"}
    set_sequence({**OK, "total_cost_usd": 0.30}, untotalled, {**OK, "total_cost_usd": 0.45})
    profile = {**PROFILE, "budget_usd": {"standard": 1.0}}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path)
    runner.node_cap_usd = 1.0

    for prompt in ("build it", "build more", "build again"):
        runner.run(role="build", schema=SCHEMA, prompt=prompt, thread="T", checkpoint_fractions=PLAIN_SLICE)

    assert [c["cost_usd"] for c in runner.calls] == [0.30, None, pytest.approx(0.15)]
    third = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[2])
    assert third[third.index("--max-budget-usd") + 1] == "1.3000", "the missing total did not reset 0.30 to 0"


# ── the ledger sees every billed attempt, not just the one that returns ─────


def test_a_transient_retry_ledgers_the_failed_attempt_before_the_success(sequenced_claude, tmp_path, conn) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))

    assert dict(runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")) == {"ok": True}
    rows = _ledger_lines(conn, "r1")
    assert len(rows) == 2, "the retried attempt was billed too and must not vanish from the ledger"
    assert [row["ok"] for row in rows] == [False, True]


def test_a_transient_retry_with_tracing_ledgers_the_renamed_trace_not_the_reused_one(
    sequenced_claude, tmp_path, conn
) -> None:
    """The retry reuses the failed attempt's filename, so its ledger row must not still point there."""
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    runner = ClaudeCodeRunner(
        PROFILE, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn),
        trace_dir=tmp_path / "trace",
    )

    runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")
    rows = _ledger_lines(conn, "r1")
    assert len(rows) == 2
    assert rows[0]["trace"] != rows[1]["trace"], "one path must not be claimed by two rows"
    assert rows[0]["trace"].endswith("arbitrate-1.error.jsonl")
    assert rows[1]["trace"].endswith("arbitrate-1.jsonl")


def _timing_out(monkeypatch, script) -> None:
    """Make the claude subprocess outlive its timeout; every other subprocess runs for real.

    The process is real, so the runner's group kill has a real pid to signal; only
    its first `wait` reports a timeout, after the process has finished.
    """
    real = subprocess.Popen

    class TimingOut(real):
        expired = False

        def wait(self, timeout=None):
            if not self.expired:
                self.expired = True
                super().wait()
                raise subprocess.TimeoutExpired(self.args, timeout)
            return super().wait(timeout)

    def fake(argv, *args, **kwargs):
        return (TimingOut if argv and argv[0] == str(script) else real)(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", fake)


def test_a_node_timeout_ledgers_one_failed_row_with_null_cost_and_still_raises(
    fake_claude, tmp_path, conn, monkeypatch
) -> None:
    _timing_out(monkeypatch, fake_claude[0])
    runner = runner_for(fake_claude, tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn), timeout=7)
    errors: list[str | None] = []
    append = runner._append_call_ledger
    monkeypatch.setattr(
        runner, "_append_call_ledger", lambda call, *, ok, error=None: (errors.append(error), append(call, ok=ok, error=error))
    )

    with pytest.raises(RunnerError, match="node 'plan' did not finish within 7s"):
        runner.run(role="plan", schema=SCHEMA, prompt="go")
    (row,) = _ledger_lines(conn, "r1")
    assert row["ok"] is False and row["cost_usd"] is None and "trace" not in row
    assert errors == ["node timeout after 7s"]


def test_a_node_timeout_with_a_trace_on_disk_ledgers_its_cost(fake_claude, tmp_path, conn, monkeypatch) -> None:
    _timing_out(monkeypatch, fake_claude[0])
    trace = tmp_path / "trace" / "plan-1.jsonl"
    fake_claude[2]({"type": "result", "total_cost_usd": 0.42})  # the node's own stream is the trace on disk
    runner = runner_for(fake_claude, tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn), trace_dir=tmp_path / "trace")

    with pytest.raises(RunnerError, match="did not finish within 1800s"):
        runner.run(role="plan", schema=SCHEMA, prompt="go")
    (row,) = _ledger_lines(conn, "r1")
    assert row["ok"] is False and row["cost_usd"] == 0.42 and row["trace"] == str(trace)


def test_trace_cost_reads_the_last_result_event_and_is_none_without_one(tmp_path) -> None:
    trace = tmp_path / "t.jsonl"
    trace.write_text('{"type": "system"}\nnot json\n{"type": "result", "total_cost_usd": 0.5}\n', encoding="utf-8")
    assert _trace_cost(trace) == 0.5
    assert _trace_cost(tmp_path / "missing.jsonl") is None
    trace.write_text('{"type": "system"}\n', encoding="utf-8")
    assert _trace_cost(trace) is None


def test_a_budget_stop_still_ledgers_the_attempt_it_spent(sequenced_claude, tmp_path, conn) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn))

    with pytest.raises(BudgetStop):
        runner.run(role="build", schema=SCHEMA, prompt="build it")
    assert [row["ok"] for row in _ledger_lines(conn, "r1")] == [False]


def test_a_patch_empty_refusal_is_not_ledgered_as_a_success(tmp_path, repo, conn) -> None:
    output = tmp_path / "output.json"
    output.write_text(
        json.dumps({"is_error": False, "total_cost_usd": 0.01, "num_turns": 1, "structured_output": {"patch": ""}}),
        encoding="utf-8",
    )
    script = tmp_path / "claude"
    script.write_text(f"#!/bin/sh\ncat {output}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    runner = ClaudeCodeRunner(
        PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo, runs_dir=tmp_path, run_id="r1", store=Store(conn)
    )
    with pytest.raises(RunnerError, match="patch_empty"):
        runner.run(role="build", schema=SCHEMA, prompt="go")
    assert [row["ok"] for row in _ledger_lines(conn, "r1")] == [False]


def test_a_patch_empty_retry_does_not_overwrite_the_failed_attempts_trace(tmp_path, repo) -> None:
    """The failed attempt must still occupy a slot in `self.calls`, or `_payload` numbers the retry's
    trace file the same as the one it just lost — the exact loss this initiative exists to close."""
    failed = tmp_path / "failed.json"
    failed.write_text(
        json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.01, "num_turns": 1, "structured_output": {"patch": ""}}) + "\n",
        encoding="utf-8",
    )
    ok = tmp_path / "ok.json"
    ok.write_text(
        json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.01, "num_turns": 1, "structured_output": {"summary": "done"}}) + "\n",
        encoding="utf-8",
    )
    marker = tmp_path / "attempted"
    script = tmp_path / "claude"
    script.write_text(
        f"#!/bin/sh\nif [ -f {marker} ]; then echo edited > built.txt; cat {ok}; else touch {marker}; cat {failed}; fi\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo, trace_dir=tmp_path / "trace")
    with pytest.raises(RunnerError, match="patch_empty"):
        runner.run(role="build", schema=SCHEMA, prompt="go")
    runner.run(role="build", schema=SCHEMA, prompt="go")
    trace_dir = tmp_path / "trace"
    failed_trace = json.loads((trace_dir / "build-1.jsonl").read_text().splitlines()[-1])
    ok_trace = json.loads((trace_dir / "build-2.jsonl").read_text().splitlines()[-1])
    assert failed_trace["structured_output"] == {"patch": ""}
    assert ok_trace["structured_output"] == {"summary": "done"}


def test_a_successful_resume_replaces_spend_with_the_reported_session_total(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(OK, REFUSED, OK, OK)
    profile = {**PROFILE, "budget_usd": {"standard": 1.0}}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)
    runner.node_cap_usd = 1.0

    runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T", checkpoint_fractions=PLAIN_SLICE)
    with pytest.raises(BudgetStop):
        runner.run(role="build", schema=SCHEMA, prompt="build more", thread="T", checkpoint_fractions=PLAIN_SLICE)
    runner.run(role="build", schema=SCHEMA, prompt="retry", thread="T", checkpoint_fractions=PLAIN_SLICE)
    runner.run(role="build", schema=SCHEMA, prompt="again", thread="T", checkpoint_fractions=PLAIN_SLICE)

    fourth = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[3])
    assert fourth[fourth.index("--max-budget-usd") + 1] == "1.0200", \
        "call 3's 0.02 is a fresh session, so its total replaces the stop's 0.97, plus the 1.00 node cap"


def test_a_threaded_budget_stop_carries_the_scratch_as_a_partial_patch(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    script.write_text(
        script.read_text().replace("#!/bin/sh\n", "#!/bin/sh\nprintf 'half a change\\n' > half-written.txt\n"),
        encoding="utf-8",
    )
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)

    with pytest.raises(BudgetStop) as exc_info:
        runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    assert "half-written.txt" in exc_info.value.partial_patch
    assert "+half a change" in exc_info.value.partial_patch


def test_a_threadless_budget_stop_drops_the_scratch_and_has_no_partial_patch(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)

    with pytest.raises(BudgetStop) as exc_info:
        runner.run(role="build", schema=SCHEMA, prompt="build it")
    argv = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    scratch = next(d for d in _add_dirs(argv) if "agent-graphs-build-" in d)
    assert not Path(scratch).exists(), "a threadless scratch is dropped as today"
    assert exc_info.value.partial_patch == ""


def test_a_non_budget_error_is_a_runner_error_not_a_budget_stop(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    with pytest.raises(RunnerError) as exc_info:
        runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")
    assert not isinstance(exc_info.value, BudgetStop)


def test_the_failed_attempt_keeps_its_trace(sequenced_claude, tmp_path) -> None:
    """A transient error nobody can count later is one nobody can fix."""
    script, set_sequence, _ = sequenced_claude
    set_sequence({**SAFEGUARD, "type": "result"}, OK)
    traces = tmp_path / "traces"
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path, trace_dir=traces)

    runner.run(role="arbitrate", schema=SCHEMA, prompt="decide")
    written = sorted(p.name for p in traces.glob("*.jsonl"))
    assert written == ["arbitrate-1.error.jsonl", "arbitrate-1.jsonl"]


def test_a_transient_failure_on_a_thread_retries_the_same_session_id(sequenced_claude, tmp_path) -> None:
    """The first call on a thread has no session the CLI is known to have kept.

    A retry that sent `--resume` there would be asking to resume a session
    that may never have been created, and would fail for a different reason
    than the attempt it was meant to repeat.
    """
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(SAFEGUARD, OK)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    assert dict(runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")) == {"ok": True}
    calls = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2, "the failed attempt and its retry, nothing more"
    assert all("--session-id" in argv and "--resume" not in argv for argv in calls), \
        "both attempts of the first call ask for the same not-yet-confirmed session"

    set_sequence(OK)
    runner.run(role="build", schema=SCHEMA, prompt="again", thread="T")
    assert runner._threads["T"]["spent_usd"] == 0.02, "the failed attempt left the total untouched, the session total is the last success's"
    third = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()][2]
    assert "--resume" in third and "--session-id" not in third, \
        "the counter only advanced once a call actually succeeded"


def test_a_wait_if_paused_hook_runs_once_before_each_threaded_dispatch_including_retries(
    sequenced_claude, tmp_path
) -> None:
    """The hook fires before the first attempt and again before its retry, never more."""
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)
    calls: list[int] = []

    def wait_if_paused() -> None:
        calls.append(1)
        if len(calls) > 2:
            raise AssertionError("wait_if_paused called more than once per dispatch")

    result = runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T", wait_if_paused=wait_if_paused)
    assert dict(result) == {"ok": True}
    assert len(calls) == 2, "the first attempt and its transient retry, one hook call each"


def test_a_threaded_run_with_wait_if_paused_none_is_unchanged(fake_claude, tmp_path, repo) -> None:
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    result = runner.run(role="plan", schema=SCHEMA, prompt="plan it", thread="T-1", wait_if_paused=None)
    assert dict(result) == {"ok": True}
    argv = recorded(fake_claude)["argv"]
    assert "--session-id" in argv, "an explicit wait_if_paused=None calls no hook and changes nothing"


def test_a_retry_resends_the_same_budget_override_as_a_guide(sequenced_claude, tmp_path) -> None:
    script, set_sequence, _ = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    set_sequence(SAFEGUARD, OK)
    runner = ClaudeCodeRunner(PROFILE, claude_bin=str(script), cwd=tmp_path)

    runner.run(role="arbitrate", schema=SCHEMA, prompt="decide", budget_usd=2.5)
    calls = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    assert all("--max-budget-usd" not in argv for argv in calls)
    assert all("$2.50" in argv[argv.index("--system-prompt") + 1] for argv in calls)


# ── the sandbox boundary is told to the node, not discovered by hitting it ──


def _system_prompt(record_path: Path) -> str:
    argv = json.loads(record_path.read_text())["argv"]
    return argv[argv.index("--system-prompt") + 1]


def _scratch_in(system: str) -> str:
    return re.search(r"scratch checkout of the target repository at (.+?), at the commit", system).group(1)


def test_the_builder_is_told_exactly_which_commands_it_may_run(fake_claude, tmp_path, repo) -> None:
    """Run 21's build was complete and was refused for evidence it was not allowed to produce."""
    _, record, _ = fake_claude
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.check_commands = ["pytest -q"]

    runner.run(role="build", schema=SCHEMA, prompt="build it")
    system = _system_prompt(record)

    assert "`pytest`" in system and "`git status`" in system
    assert "refused by the sandbox before it runs" in system
    assert "a refusal is not evidence" in system


def test_the_permitted_list_is_the_list_that_is_enforced(fake_claude, tmp_path, repo) -> None:
    """One source. A prompt naming a different set than `--allowedTools` leaves
    the boundary something the builder still has to find by hitting it."""
    _, record, _ = fake_claude
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Bash"]
    runner.check_commands = ["uv run pytest", "ruff check"]

    runner.run(role="build", schema=SCHEMA, prompt="build it")
    argv = json.loads(record.read_text())["argv"]
    enforced = argv[argv.index("--allowedTools") + 1 : argv.index("--tools")]
    system = _system_prompt(record)

    scratch = _scratch_in(system)
    assert enforced == [
        "Bash(uv:*)",
        "Bash(ruff:*)",
        "Bash(python -m ruff:*)",
        "Bash(python3 -m ruff:*)",
        "Bash(uv run ruff:*)",
        "Bash(uv run --frozen ruff:*)",
        "Bash(git status:*)",
        "Bash(git diff:*)",
        "Bash(git add:*)",
        f"Bash(git -C {scratch} status:*)",
        f"Bash(git -C {scratch} diff:*)",
        f"Bash(git -C {scratch} add:*)",
    ]
    for name in enforced:
        assert f"`{name[len('Bash('):-len(':*)')]}`" in system


def test_python_tool_checks_also_permit_the_uv_run_forms(fake_claude, tmp_path, repo) -> None:
    _, record, _ = fake_claude
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Bash"]
    runner.check_commands = ["pytest -q", "ruff check ."]
    runner.run(role="build", schema=SCHEMA, prompt="build it")
    argv = json.loads(record.read_text())["argv"]
    enforced = argv[argv.index("--allowedTools") + 1 : argv.index("--tools")]
    assert "Bash(uv run pytest:*)" in enforced
    assert "Bash(uv run --frozen ruff:*)" in enforced


def test_a_build_may_run_git_dash_c_on_its_own_scratch_and_nowhere_else(fake_claude, tmp_path, repo) -> None:
    _, record, _ = fake_claude
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Bash"]
    runner.run(role="build", schema=SCHEMA, prompt="build it")
    argv = json.loads(record.read_text())["argv"]
    enforced = argv[argv.index("--allowedTools") + 1 : argv.index("--tools")]
    assert f"Bash(git -C {_scratch_in(_system_prompt(record))} diff:*)" in enforced
    assert "Bash(git -C:*)" not in enforced
    runner.tools["review_charter"] = ["Read", "Bash"]
    runner.run(role="review_charter", schema=SCHEMA, prompt="review it")
    argv = json.loads(record.read_text())["argv"]
    assert not [name for name in argv[argv.index("--allowedTools") + 1 : argv.index("--tools")] if "git -C" in name]


def test_a_scratch_path_a_prefix_rule_cannot_match_gets_no_git_dash_c(fake_claude, tmp_path) -> None:
    runner = runner_for(fake_claude, tmp_path)
    assert not [name for name in runner._allowed_bash(Path("/tmp/a b/tree")) if "git -C" in name]


def test_a_scratch_links_the_target_repos_venv_and_dropping_it_keeps_the_target(fake_claude, tmp_path, repo) -> None:
    """`.venv/` ignores directories only; the link must still stay out of the build's diff."""
    (repo / ".venv").mkdir()
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    parent, scratch = runner._make_scratch("build")
    try:
        assert (scratch / ".venv").is_symlink()
        assert (scratch / ".venv").resolve() == (repo / ".venv").resolve()
        diff = subprocess.run(_DIFF_CMD, shell=True, cwd=scratch, capture_output=True, text=True)
        assert (diff.returncode, diff.stdout) == (0, "")
    finally:
        runner._drop_scratch(parent, scratch)
    assert (repo / ".venv").is_dir()


def _git_in(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _scratch_with_empty_and_full_new_files(tmp_path: Path) -> tuple[Path, str]:
    """A one-commit repo holding `base.txt`, then an empty `empty.txt` and a non-empty `full.txt`; returns it and the diff."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _git_in(scratch, "init", "-q")
    (scratch / "base.txt").write_text("base\n")
    _git_in(scratch, "add", "-A")
    _git_in(scratch, "commit", "-q", "-m", "base")
    (scratch / "empty.txt").write_bytes(b"")
    (scratch / "full.txt").write_text("full\n")
    diff = subprocess.run(_DIFF_CMD, shell=True, cwd=scratch, capture_output=True, text=True)
    assert diff.returncode == 0, diff.stderr
    return scratch, diff.stdout


def test_diff_cmd_names_an_empty_new_file_as_a_header_only_block(tmp_path) -> None:
    _, patch = _scratch_with_empty_and_full_new_files(tmp_path)
    assert "diff --git a/empty.txt b/empty.txt" in patch
    assert "diff --git a/full.txt b/full.txt" in patch
    empty_block = patch.split("diff --git a/empty.txt b/empty.txt", 1)[1].split("diff --git", 1)[0]
    assert "new file mode 100644" in empty_block
    assert re.search(r"^index 0{40}\.\.[0-9a-f]{40}$", empty_block, re.MULTILINE)
    assert "+++" not in empty_block


def test_the_diff_cmd_patch_replays_the_empty_file_through_apply_reported_patch(tmp_path) -> None:
    scratch, patch = _scratch_with_empty_and_full_new_files(tmp_path)
    fresh = tmp_path / "fresh"
    _git_in(tmp_path, "clone", "-q", str(scratch), str(fresh))
    assert apply_reported_patch(fresh, patch) is True
    assert (fresh / "full.txt").read_text() == "full\n"
    assert (fresh / "empty.txt").is_file()
    assert (fresh / "empty.txt").stat().st_size == 0


def test_the_diff_cmd_patch_replays_the_empty_file_through_the_harness_apply_patch(tmp_path) -> None:
    scratch, patch = _scratch_with_empty_and_full_new_files(tmp_path)
    fresh = tmp_path / "fresh"
    _git_in(tmp_path, "clone", "-q", str(scratch), str(fresh))
    ok, detail = apply_harness_patch(patch, fresh)
    assert ok, detail
    assert (fresh / "full.txt").read_text() == "full\n"
    assert (fresh / "empty.txt").is_file()
    assert (fresh / "empty.txt").stat().st_size == 0


def test_python_tool_checks_also_permit_the_python_m_form(fake_claude, tmp_path, repo) -> None:
    """Builders run `python -m pytest`; the first-word entry alone denied it every build."""
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.check_commands = ["ruff check .", "pytest -q"]
    allowed = runner._allowed_bash()
    for name in ("Bash(python -m pytest:*)", "Bash(python -m ruff:*)", "Bash(python3 -m pytest:*)", "Bash(python3 -m ruff:*)"):
        assert name in allowed
    runner.check_commands = ["uv run pytest"]
    assert not any("-m" in name for name in runner._allowed_bash()), "only Python-tool checks gain the -m form"


def test_the_builder_is_told_each_check_verbatim_and_that_compound_commands_are_denied(fake_claude, tmp_path, repo) -> None:
    _, record, _ = fake_claude
    runner = runner_for(fake_claude, tmp_path, repo_dir=repo)
    runner.tools["build"] = ["Read", "Write", "Edit", "Bash"]
    runner.check_commands = ["ruff check .", "pytest -q"]
    runner.run(role="build", schema=SCHEMA, prompt="build it")
    system = _system_prompt(record)
    for cmd in runner.check_commands:
        assert f"`{cmd}`" in system
    assert "`python -m pytest -q`" in system
    assert "no `cd ... &&` prefix is needed" in system
    assert "denied as a whole" in system


# ── tier resolution: override, caller, profile default, floor ────────────────


def _tier_run(fake_claude, tmp_path, profile=None, **call):
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **(profile or {})}, claude_bin=str(script), cwd=tmp_path)
    decision = runner.run(role="plan", schema=SCHEMA, prompt="go", **call).decision
    argv = recorded(fake_claude)["argv"]
    return decision, argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]


def test_a_profile_default_beats_default_tier(fake_claude, tmp_path) -> None:
    d, model, effort = _tier_run(fake_claude, tmp_path, {"defaults": {"plan": "deep"}})
    assert (d.chosen_tier, d.reason, model, effort) == ("judge", "profile_default", "opus", "xhigh")


def test_a_tier_override_beats_a_profile_default(fake_claude, tmp_path) -> None:
    d, model, _ = _tier_run(fake_claude, tmp_path, {"defaults": {"plan": "deep"}, "tier_overrides": {"plan": "cheap"}})
    assert (d.chosen_tier, d.reason, model) == ("extract", "override", "haiku")


def test_no_tier_and_no_default_lands_on_the_floor(fake_claude, tmp_path) -> None:
    d, model, _ = _tier_run(fake_claude, tmp_path)
    assert (d.requested_tier, d.chosen_tier, d.reason, model) == ("standard", "reason", "floor", "sonnet")


def test_a_tier_the_caller_named_beats_a_profile_default(fake_claude, tmp_path) -> None:
    d, model, _ = _tier_run(fake_claude, tmp_path, {"defaults": {"plan": "cheap"}}, tier="deep")
    assert (d.chosen_tier, d.reason, model) == ("judge", "caller", "opus")


def test_an_explicit_budget_is_recorded_as_given_and_effort_comes_from_the_tier(fake_claude, tmp_path) -> None:
    d, _, _ = _tier_run(fake_claude, tmp_path, tier="deep", budget_usd=0.5)
    assert (d.budget_usd, d.effort, d.clipped_by) == (0.5, "xhigh", None)


def test_a_profile_default_naming_an_unbound_tier_is_named(fake_claude, tmp_path) -> None:
    with pytest.raises(RunnerError, match="no model for tier 'huge'"):
        _tier_run(fake_claude, tmp_path, {"defaults": {"plan": "huge"}})


BY_TIER = {"scope_epic": "cheap", "build": "standard", "arbitrate": "deep"}
BY_CLASS = {"scope_epic": "extract", "build": "reason", "arbitrate": "judge"}
BOUND = {"classes": {"extract": "haiku", "reason": "sonnet", "judge": "opus"}}


def _role_run(fake_claude, tmp_path, role, profile):
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **BOUND, **profile}, claude_bin=str(script), cwd=tmp_path)
    decision = runner.run(role=role, schema=SCHEMA, prompt="go").decision
    argv = recorded(fake_claude)["argv"]
    return decision.chosen_tier, decision.reason, argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]


@pytest.mark.parametrize("role", sorted(BY_TIER))
@pytest.mark.parametrize("key", ["defaults", "tier_overrides"])
def test_a_class_named_profile_resolves_like_the_tier_named_one(fake_claude, tmp_path, role, key) -> None:
    by_tier = _role_run(fake_claude, tmp_path, role, {key: BY_TIER})
    by_class = _role_run(fake_claude, tmp_path, role, {key: BY_CLASS})
    assert by_class == by_tier


def test_a_caller_may_name_a_class(fake_claude, tmp_path) -> None:
    d, model, _ = _tier_run(fake_claude, tmp_path, BOUND, tier="judge")
    assert (d.chosen_tier, d.reason, model) == ("judge", "caller", "opus")


def test_a_garbage_name_still_raises_and_names_both_vocabularies(fake_claude, tmp_path) -> None:
    with pytest.raises(RunnerError, match="cheap, standard, deep or extract, reason, judge, frontier"):
        _tier_run(fake_claude, tmp_path, {"tiers": {"cheap": "h", "standard": "s", "deep": "d", "bogus": "b"}, "defaults": {"plan": "bogus"}})


# ── the profile `classes` map ────────────────────────────────────────────────

CLASSES_PROFILE = {"classes": {"extract": ["haiku", "haiku-2"], "reason": "sonnet", "judge": ["opus", "opus-2"]}}


def test_a_class_resolves_to_the_first_classes_entry(fake_claude, tmp_path) -> None:
    d, model, _ = _tier_run(fake_claude, tmp_path, CLASSES_PROFILE, tier="deep")
    assert (d.chosen_tier, model) == ("judge", "opus")


def test_a_profile_without_classes_still_uses_the_tiers_map(fake_claude, tmp_path) -> None:
    d, model, _ = _tier_run(fake_claude, tmp_path, {"tiers": {"cheap": "h", "standard": "s", "deep": "d"}}, tier="deep")
    assert (d.chosen_tier, model) == ("judge", "d")


def test_a_class_the_profile_does_not_bind_falls_to_the_floor_model(fake_claude, tmp_path) -> None:
    _, model, _ = _tier_run(fake_claude, tmp_path, {"classes": {"extract": "haiku", "reason": "sonnet"}}, tier="deep")
    assert model == "haiku"


def test_a_class_keyed_effort_beats_the_legacy_tier_name(fake_claude, tmp_path) -> None:
    _, _, effort = _tier_run(fake_claude, tmp_path, {**CLASSES_PROFILE, "effort": {"judge": "max"}}, tier="deep")
    assert effort == "max"


def test_effort_without_a_class_key_reads_the_legacy_tier_name(fake_claude, tmp_path) -> None:
    _, _, effort = _tier_run(fake_claude, tmp_path, CLASSES_PROFILE, tier="deep")
    assert effort == "xhigh"


def test_a_safeguard_refusal_retries_on_the_next_classes_entry(sequenced_claude, tmp_path, conn) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(SAFEGUARD, OK)
    runner = ClaudeCodeRunner(
        {**PROFILE, **CLASSES_PROFILE}, claude_bin=str(script), cwd=tmp_path, runs_dir=tmp_path, run_id="r1", store=Store(conn)
    )
    runner.run(role="arbitrate", schema=SCHEMA, prompt="decide", tier="deep")
    assert [row["model"] for row in _ledger_lines(conn, "r1")] == ["opus", "opus-2"]


# ── a supplied shadow router decision is recorded, never obeyed ─────────────


ROUTER_FIELDS = ("router_tier", "router_reason", "router_model", "router_effort", "router_budget_usd", "router_clipped_by")


def _shadow_decision() -> RouterDecision:
    return RouterDecision(
        chosen_class="cheap",
        model="haiku-elsewhere",
        effort="low",
        budget_usd=0.25,
        reasons=("small diff", "no risky surface"),
        clipped_by=("chair_budget",),
    )


def _router_run(fake_claude, tmp_path, mode, decision):
    script, _, _ = fake_claude
    profile = PROFILE if mode is None else {**PROFILE, "router": mode}
    runner = ClaudeCodeRunner(profile, claude_bin=str(script), cwd=tmp_path)
    return runner.run(role="plan", tier="deep", schema=SCHEMA, prompt="go", router_decision=decision).decision


def test_shadow_fills_the_router_fields_and_leaves_the_run_class_and_model_alone(fake_claude, tmp_path) -> None:
    decision = _router_run(fake_claude, tmp_path, "shadow", _shadow_decision())
    assert decision.router_tier == "cheap"
    assert decision.router_reason == "small diff; no risky surface"
    assert decision.router_model == "haiku-elsewhere"
    assert decision.router_effort == "low"
    assert decision.router_budget_usd == 0.25
    assert decision.router_clipped_by == ("chair_budget",)
    assert decision.chosen_tier == "judge"
    assert decision.model_id == "opus"
    argv = recorded(fake_claude)["argv"]
    assert argv[argv.index("--model") + 1] == "opus"


@pytest.mark.parametrize("mode", [None, "off"])
def test_off_leaves_the_router_fields_none(fake_claude, tmp_path, mode) -> None:
    decision = _router_run(fake_claude, tmp_path, mode, _shadow_decision())
    assert [getattr(decision, f) for f in ROUTER_FIELDS] == [None] * len(ROUTER_FIELDS)


def test_on_warns_once_per_runner_and_acts_as_shadow(fake_claude, tmp_path, caplog) -> None:
    shadow = _router_run(fake_claude, tmp_path, "shadow", _shadow_decision())
    script, _, _ = fake_claude
    with caplog.at_level("WARNING", logger="runner.claude_code_runner"):
        runner = ClaudeCodeRunner({**PROFILE, "router": "on"}, claude_bin=str(script), cwd=tmp_path)
        decisions = [
            runner.run(role="plan", tier="deep", schema=SCHEMA, prompt="go", router_decision=_shadow_decision()).decision
            for _ in range(2)
        ]
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "profile router 'on' is not implemented; acting as 'shadow'"
    ]
    for decision in decisions:
        assert [getattr(decision, f) for f in ROUTER_FIELDS] == [getattr(shadow, f) for f in ROUTER_FIELDS]
        assert (decision.chosen_tier, decision.model_id) == ("judge", "opus")


@pytest.mark.parametrize(("text", "mode"), [("router: on", "on"), ("router: off", "off"), ("router: shadow", "shadow"), ("{}", "off")])
def test_a_yaml_profile_router_value_reaches_its_mode(tmp_path, text, mode) -> None:
    profile = {**PROFILE, **yaml.safe_load(text)}
    assert ClaudeCodeRunner(profile, claude_bin="claude", cwd=tmp_path).router_mode == mode


def test_an_unrecognised_router_value_warns_and_acts_as_off(tmp_path, caplog) -> None:
    with caplog.at_level("WARNING", logger="runner.claude_code_runner"):
        runner = ClaudeCodeRunner({**PROFILE, "router": "shadw"}, claude_bin="claude", cwd=tmp_path)
    assert runner.router_mode == "off"
    assert [r.getMessage() for r in caplog.records] == ["profile router 'shadw' is not off, shadow or on; acting as 'off'"]


def test_a_call_with_no_decision_leaves_the_router_fields_none(fake_claude, tmp_path) -> None:
    decision = _router_run(fake_claude, tmp_path, "shadow", None)
    assert [getattr(decision, f) for f in ROUTER_FIELDS] == [None] * len(ROUTER_FIELDS)


# ── the chair ceiling ────────────────────────────────────────────────────────

# The contract as the tools repository publishes it, pasted so no file from that repository is read.
CHAIR_CONTRACT = '{"env": "COXSWAIN_CHAIR_MODEL", "aliases": ["sonnet", "opus", "haiku"]}'
CHAIR_ENV = json.loads(CHAIR_CONTRACT)["env"]
CHAIR_ALIASES = json.loads(CHAIR_CONTRACT)["aliases"]


@pytest.fixture(autouse=True)
def _opus_chair(monkeypatch) -> None:
    """An opus chair clamps no seat, so the reason strings the older tests assert stay exact."""
    monkeypatch.setenv(CHAIR_ENV, "opus")


def _chair_run(fake_claude, tmp_path, role="build", profile=None):
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **(profile or {})}, claude_bin=str(script), cwd=tmp_path)
    decision = runner.run(role=role, schema=SCHEMA, prompt="go", tier="deep").decision
    argv = recorded(fake_claude)["argv"]
    return decision, argv[argv.index("--model") + 1]


def test_the_contract_aliases_are_the_three_chair_models() -> None:
    assert CHAIR_ALIASES == ["sonnet", "opus", "haiku"]


def test_a_sonnet_chair_lowers_a_deep_build_to_sonnet_and_logs_chair_ceiling(fake_claude, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(CHAIR_ENV, "sonnet")
    d, model = _chair_run(fake_claude, tmp_path)
    assert (d.chosen_tier, d.reason, model) == ("reason", "caller; chair_ceiling", "sonnet")


def test_an_exempt_role_keeps_opus_under_a_sonnet_chair(fake_claude, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(CHAIR_ENV, "sonnet")
    d, model = _chair_run(fake_claude, tmp_path, "validate_phase", {"chair_ceiling_exempt": ["validate_phase"]})
    assert (d.chosen_tier, d.reason, model) == ("judge", "caller", "opus")


def test_an_opus_chair_clamps_nothing(fake_claude, tmp_path) -> None:
    d, model = _chair_run(fake_claude, tmp_path)
    assert (d.chosen_tier, d.reason, model) == ("judge", "caller", "opus")


def test_an_unset_chair_clamps_nothing_and_the_log_says_why(fake_claude, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(CHAIR_ENV)
    d, model = _chair_run(fake_claude, tmp_path)
    assert (d.chosen_tier, d.reason, model) == ("judge", "caller; no chair model given", "opus")


def test_an_unknown_chair_alias_clamps_nothing_and_the_log_names_it(fake_claude, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(CHAIR_ENV, "gpt-x")
    d, model = _chair_run(fake_claude, tmp_path)
    assert (d.chosen_tier, d.reason, model) == ("judge", "caller; unknown chair model 'gpt-x'", "opus")


@pytest.mark.parametrize(
    ("ceiling", "passed", "threshold"),
    [(6.0, 0, 6.0), (6.0, 1, 12.0), (6.0, 2, 18.0)],
)
def test_the_next_runaway_checkpoint_is_one_ceiling_further_for_each_one_passed(ceiling, passed, threshold) -> None:
    assert _runaway_threshold(ceiling, passed) == threshold


def test_a_session_past_one_runaway_checkpoint_is_sent_what_is_left_to_the_next(fake_claude, tmp_path) -> None:
    script, _, _ = fake_claude
    runner = ClaudeCodeRunner({**PROFILE, **_RUNAWAY}, claude_bin=str(script), cwd=tmp_path)
    argv = runner._argv(model="sonnet", tier="standard", tools=[], schema=SCHEMA, system="", role="build", spent_usd=6.4, runaway_passed=1)
    assert argv[argv.index("--max-budget-usd") + 1] == "5.6000", "never $0 after a go: the ceiling is a checkpoint, not a kill"


def test_a_threaded_runaway_stop_is_a_checkpoint_with_the_partial_patch_and_the_session_resumes(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, calls = sequenced_claude
    argv_log = tmp_path / "argvs.jsonl"
    script.write_text(
        script.read_text().replace("#!/bin/sh\n", "#!/bin/sh\nprintf 'half a change\\n' > half-written.txt\n"),
        encoding="utf-8",
    )
    set_sequence({**REFUSED, "total_cost_usd": 6.2}, OK)
    runner = ClaudeCodeRunner({**PROFILE, **_RUNAWAY}, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)

    with pytest.raises(BudgetStop) as stop:
        runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    assert stop.value.checkpoint_index is not None
    assert "error_runaway_ceiling" in stop.value.detail
    assert "+half a change" in stop.value.partial_patch
    assert stop.value.session

    assert runner.run(role="build", schema=SCHEMA, prompt="go on", thread="T")["ok"] is True
    first, second = (json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines())
    assert first[first.index("--max-budget-usd") + 1] == "6.0000"
    assert float(second[second.index("--max-budget-usd") + 1]) == pytest.approx(12.0 - 6.2), "sent the next checkpoint, not $0"
    assert stop.value.session in second, "the same session carries on, not a new one"


def test_a_threaded_node_cap_stop_carries_no_checkpoint_index(sequenced_claude, tmp_path, repo) -> None:
    script, set_sequence, _ = sequenced_claude
    set_sequence(REFUSED)
    runner = ClaudeCodeRunner({**PROFILE, **_RUNAWAY}, claude_bin=str(script), cwd=tmp_path, repo_dir=repo)
    runner.node_cap_usd = 0.5

    with pytest.raises(BudgetStop) as stop:
        runner.run(role="build", schema=SCHEMA, prompt="build it", thread="T")
    assert "error_spend_cap" in stop.value.detail
    assert stop.value.checkpoint_index is None
