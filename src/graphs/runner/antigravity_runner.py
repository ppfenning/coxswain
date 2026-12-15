"""Runs read-only nodes as headless Antigravity CLI sessions (`agy -p`) with structured output.

One node is one `agy -p PROMPT --output-format json --json-schema SCHEMA` call on the host's own login: the
subscription pays, so a call costs 0.0 dollars and records its tokens instead, and no budget flag is ever sent (the
CLI has none). The answer is the result's `structured_output`, the same contract the Claude Code runner reads from
`claude --json-schema`. With a trace directory the trace file gets one `type: result` line, built from the json
reply, in the shape `runs top` and `runs trace` read.

The flags sent are only the ones the owner ruling of 2026-12-07 verified on agy 1.5.25: `-p`, `--output-format json`,
`--json-schema`, `--model`, `--effort` and `--mode plan`. The child runs with the checkout as its working directory,
and the subprocess timeout is the only bound on a call.

Only read-only roles run here, always in `--mode plan`. A role whose profile grants a write tool is refused before
any call: write sandboxing is a later phase.

agy keeps its login in the OS keyring on a desktop host, which a headless run cannot read; with no D-Bus session bus
it reads the token file under `~/.gemini/antigravity-cli/`. So the child never sees `DBUS_SESSION_BUS_ADDRESS`.

The pure core (argv, environment, output parsing, failure kind, the call row, the trace line) is separate from the
one edge, `AntigravityRunner.run`, which gathers inputs, runs the CLI and records the call.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import uuid
import warnings
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from runner.anthropic_runner import (
    DEFAULT_TIER,
    AnthropicRunner,
    _as_caller,
    _class_model,
    _classes_map,
    _decision,
    _router_mode,
    _tier_map,
)
from runner.decision_log import RouterDecision, to_row
from runner.protocol import LimitStop, NodeResult, RunnerError
from runner.tier_resolution import CLASSES, TIERS, Hints, resolve, to_class, to_tier

if TYPE_CHECKING:
    from harness.store_write import Store

__all__ = ["AntigravityRunner", "agy_prompt", "prompt_fits"]

PROVIDER = "antigravity"

# The CLI's own flag and field names: only those the owner ruling of 2026-12-07 verified on agy 1.5.25. A version
# change is an edit here and nowhere else.
FLAG_PRINT = "-p"
FLAG_OUTPUT_FORMAT = "--output-format"
FLAG_JSON_SCHEMA = "--json-schema"
FLAG_MODEL = "--model"
FLAG_EFFORT = "--effort"
FLAG_MODE = "--mode"
OUTPUT_JSON = "json"
READ_ONLY_MODE = "plan"
STATUS_SUCCESS = "SUCCESS"
KEYRING_BUS_ENV = "DBUS_SESSION_BUS_ADDRESS"

# The profile's tool vocabulary is Claude Code's; any of these makes a role a writer.
WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"})
# The prompt is one argv string, and Linux refuses a single argument over 128 KiB.
MAX_PROMPT_BYTES = 120_000

_LIMIT_TEXT = re.compile(r"quota|rate.?limit|usage limit|limit (?:reached|exceeded)|resource.?exhausted", re.IGNORECASE)
_AUTH_TEXT = re.compile(r"authenticat|unauthori[sz]ed|oauth|not logged in|log ?in|credential", re.IGNORECASE)

FailureKind = Literal["limit", "auth", "error"]


# ── pure core ────────────────────────────────────────────────────────────────


def agy_argv(
    command: str,
    prompt: str,
    *,
    model: str,
    effort: str,
    schema: Mapping[str, Any],
) -> list[str]:
    """Pure. One read-only `agy -p` call: json output, the schema inline, plan mode, and no other flag."""
    return [
        command, FLAG_PRINT, prompt,
        FLAG_OUTPUT_FORMAT, OUTPUT_JSON,
        FLAG_JSON_SCHEMA, json.dumps(dict(schema), separators=(",", ":")),
        FLAG_MODEL, model,
        FLAG_EFFORT, effort,
        FLAG_MODE, READ_ONLY_MODE,
    ]


def agy_prompt(system: str, prompt: str) -> str:
    """Pure. The one prompt string agy is sent: the skill body and context packs, a blank line, then the prompt."""
    return f"{system}\n\n{prompt}" if system else prompt


def prompt_fits(text: str, limit: int) -> bool:
    """Pure. Whether `text`, UTF-8 encoded as the argv string carries it, is at most `limit` bytes."""
    return len(text.encode("utf-8")) <= limit


def agy_env(environ: Mapping[str, str]) -> dict[str, str]:
    """Pure. `environ` without the D-Bus session bus, so agy reads its token file and never the desktop keyring."""
    return {k: v for k, v in environ.items() if k != KEYRING_BUS_ENV}


def write_refusal(role: str, tools: Sequence[str]) -> str | None:
    """Pure. Why `role` may not run here, or None: a granted write tool needs the sandbox no phase has built yet."""
    writes = sorted(set(tools) & WRITE_TOOLS)
    if not writes:
        return None
    return (
        f"node '{role}' is granted write tools ({', '.join(writes)}) and the antigravity runner runs read-only roles "
        "only: write sandboxing is not built yet"
    )


def agy_result(stdout: str) -> dict[str, Any] | None:
    """Pure. The result object: the whole json reply when it is one object, else None."""
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def failure_kind(text: str) -> FailureKind:
    """Pure. What a failure's text says it was: the account's quota (a limit stop), the login, or anything else."""
    if _LIMIT_TEXT.search(text):
        return "limit"
    if _AUTH_TEXT.search(text):
        return "auth"
    return "error"


def structured_answer(result: Mapping[str, Any]) -> dict[str, Any] | None:
    """Pure. The answer object: `structured_output`, else the response text when that alone parses as an object."""
    data = result.get("structured_output")
    if data is None:
        try:
            data = json.loads(str(result.get("response") or ""))
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


def agy_call_fields(
    role: str, tier: str, model: str, tools: Sequence[str], result: Mapping[str, Any], task_id: str | None = None
) -> dict[str, Any]:
    """Pure. The call row, in the Claude Code runner's shape: provider antigravity, cost 0.0, the CLI's own tokens."""
    raw = result.get("usage")
    usage: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    seconds = result.get("duration_seconds")
    fresh, cached = int(usage.get("input_tokens") or 0), int(usage.get("cache_read_tokens") or 0)
    return {
        "role": role,
        "provider": PROVIDER,
        "task_id": task_id,
        "tier": tier,
        "model": model,
        "tools": list(tools),
        "cost_usd": 0.0,
        "turns": result.get("num_turns"),
        "duration_ms": round(float(seconds) * 1000) if isinstance(seconds, int | float) else None,
        "input_tokens": fresh,
        "cache_read_tokens": cached,
        "cache_creation_tokens": 0,
        "input_total": fresh + cached,
        "output_tokens": int(usage.get("output_tokens") or 0),
        "thinking_tokens": int(usage.get("thinking_tokens") or 0),
        **({"session": result["conversation_id"]} if result.get("conversation_id") else {}),
    }


def trace_result_event(result: Mapping[str, Any]) -> dict[str, Any]:
    """Pure. The `type: result` line a trace reader takes turns, cost and outcome from, built from agy's result."""
    ok = result.get("status") == STATUS_SUCCESS
    return {
        "type": "result",
        "subtype": "success" if ok else "error",
        "is_error": not ok,
        "num_turns": result.get("num_turns"),
        "total_cost_usd": 0.0,
        "usage": result.get("usage"),
        "session_id": result.get("conversation_id"),
        **({} if ok else {"result": str(result.get("error") or result.get("response") or "")}),
    }


# ── edge ─────────────────────────────────────────────────────────────────────


class AntigravityRunner:
    """Runs read-only nodes as headless `agy -p` sessions on the host's own login."""

    provider = PROVIDER
    max_prompt_bytes = MAX_PROMPT_BYTES

    def __init__(
        self,
        profile: Mapping[str, Any],
        *,
        role_skills: Mapping[str, str] | None = None,
        cwd: Path | str | None = None,
        repo_dir: Path | str | None = None,
        timeout: int = 1800,
        trace_dir: Path | str | None = None,
        store: Store | None = None,
        run_id: str | None = None,
    ) -> None:
        self.profile = dict(profile)
        self.role_skills = dict(role_skills or {})
        self.capabilities = dict(self.profile.get("capabilities") or {})
        self.tiers = dict(self.profile.get("tiers") or {})
        if not self.tiers:
            raise RunnerError("provider profile declares no tiers")
        self.classes = _classes_map(self.profile)
        self.tier_overrides = _tier_map(self.profile, "tier_overrides")
        self.profile_defaults = _tier_map(self.profile, "defaults")
        self.floor = str(self.profile.get("floor") or TIERS[0])
        if to_class(self.floor) is None:
            raise RunnerError(f"provider profile 'floor' must be one of {', '.join(TIERS)} or {', '.join(CLASSES)}")
        self.router_mode = _router_mode(self.profile)
        raw_tools = self.profile.get("tools") or {}
        if not isinstance(raw_tools, Mapping):
            raise RunnerError("provider profile 'tools' must map role -> list of tool names")
        self.tools = {str(role): [str(t) for t in (names or [])] for role, names in raw_tools.items()}
        self.effort = {str(k): str(v) for k, v in (self.profile.get("effort") or {}).items()}
        self.command = str(self.profile.get("command") or "agy")
        self.cwd = Path(cwd).expanduser().resolve() if cwd else Path.cwd()
        self.repo_dir: Path | None = Path(repo_dir).expanduser().resolve() if repo_dir else None
        self.timeout = timeout
        self.trace_dir: Path | None = Path(trace_dir).expanduser() if trace_dir else None
        self.store = store
        self.run_id = run_id
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._store_seq = 0
        self._traces: dict[str, int] = {}

    def _model_for(self, tier: str, chosen_class: str | None) -> str:
        model = _class_model(self.classes, chosen_class) or self.tiers.get(tier)
        if not model:
            raise RunnerError(f"provider profile has no model for tier '{tier}'; it declares: {', '.join(sorted(self.tiers))}")
        return str(model[0]) if isinstance(model, list) else str(model)

    def full_prompt(self, role: str, prompt: str, context: Sequence[str] = ()) -> str:
        """The prompt `run` would send for `role`: its skill body and context packs, read here, then `prompt`."""
        body = self.role_skills.get(role)
        return agy_prompt(AnthropicRunner._read_context([body, *context] if body else list(context)), prompt)

    def _trace_path(self, role: str) -> Path:
        assert self.trace_dir is not None
        with self._lock:
            n = self._traces.get(role, 0) + 1
            self._traces[role] = n
        return self.trace_dir / f"{role}-{n}.jsonl"

    def _record(self, call: Mapping[str, Any], decision: Mapping[str, Any] | None) -> None:
        """Keep the call and write it to the store; no decision means it did not stand. A store error only warns."""
        self.calls.append({**call, "decision": decision} if decision is not None else dict(call))
        if self.store is None or not self.run_id:
            return
        from harness.store_write import split_phase_id  # here, not at the top: harness imports the runners

        run_id, phase_id = split_phase_id(self.run_id)
        with self._lock:
            self._store_seq += 1
            seq = self._store_seq
        try:
            self.store.record_call(
                {**call, "ts": datetime.now(UTC).isoformat(), "ok": decision is not None},
                decision, run_id=run_id, seq=seq, phase_id=phase_id or None,
            )
        except Exception as exc:
            warnings.warn(f"store write failed for call {call.get('id')}: {exc}", RuntimeWarning, stacklevel=2)

    def run(
        self,
        *,
        role: str,
        tier: str | None = None,
        hints: Hints | None = None,
        schema: Mapping[str, Any],
        prompt: str,
        context: Sequence[str] = (),
        thread: str | None = None,
        budget_usd: float | None = None,
        task: str | None = None,
        router_decision: RouterDecision | None = None,
        wait_if_paused: Callable[[], None] | None = None,
    ) -> NodeResult:
        # `thread` is ignored: agy sessions are not resumed here. `budget_usd` is recorded, never sent.
        tools = self.tools.get(role, [])
        refusal = write_refusal(role, tools)
        if refusal:
            raise RunnerError(refusal)
        requested_tier = tier or DEFAULT_TIER
        if to_class(requested_tier) is None:
            raise RunnerError(f"node '{role}' asked for tier '{requested_tier}'; the tiers are {', '.join(TIERS)} or a class")
        resolution = _as_caller(resolve(role, hints, self.tier_overrides, self.profile_defaults, requested_tier, self.floor))
        model = self._model_for(resolution.tier, resolution.chosen_class)
        effort = self.effort.get(resolution.chosen_class or "") or self.effort.get(to_tier(resolution.tier), "high")
        full_prompt = self.full_prompt(role, prompt, context)
        if not prompt_fits(full_prompt, MAX_PROMPT_BYTES):
            raise RunnerError(f"node '{role}': prompt is over {MAX_PROMPT_BYTES} bytes, more than one argv string holds")
        workdir = self.repo_dir or self.cwd
        argv = agy_argv(self.command, full_prompt, model=model, effort=effort, schema=schema)
        decision = _decision(
            role=role, requested_tier=requested_tier, resolution=resolution, model_id=model, effort=effort,
            budget_usd=budget_usd, task=task,
            router_decision=router_decision if self.router_mode in ("shadow", "on") else None,
        )
        call: dict[str, Any] = {"id": str(uuid.uuid4()), **agy_call_fields(role, resolution.tier, model, tools, {}, task)}
        if wait_if_paused is not None:
            wait_if_paused()
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, cwd=workdir, env=agy_env(os.environ),
                timeout=self.timeout, check=False,
            )
        except FileNotFoundError as exc:
            raise RunnerError(f"'{self.command}' not found; is the Antigravity CLI installed and on PATH?") from exc
        except subprocess.TimeoutExpired as exc:
            self._record(call, None)
            raise RunnerError(f"node '{role}' did not finish within {self.timeout}s") from exc
        stdout = (proc.stdout or "").strip()
        result = agy_result(stdout)
        if result is not None:
            call = {"id": call["id"], **agy_call_fields(role, resolution.tier, model, tools, result, task)}
            if self.trace_dir is not None:
                path = self._trace_path(role)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(trace_result_event(result)) + "\n", encoding="utf-8")
                call["trace"] = str(path)
        if result is None or result.get("status") != STATUS_SUCCESS:
            said = str((result or {}).get("error") or (result or {}).get("response") or proc.stderr or stdout)[-800:]
            self._record(call, None)
            kind = failure_kind(said)
            if kind == "limit":
                raise LimitStop(detail=said)
            if kind == "auth":
                raise RunnerError(
                    f"node '{role}': agy could not authenticate (log in with `agy`; a headless run reads the token "
                    f"file under ~/.gemini/antigravity-cli/): {said}"
                )
            raise RunnerError(f"node '{role}' failed in agy (exit {proc.returncode}): {said}")
        data = structured_answer(result)
        if data is None:
            self._record(call, None)
            raise RunnerError(f"node '{role}' returned no structured output object")
        self._record(call, to_row(decision))
        answer = NodeResult(data)
        answer.decision = decision
        return answer
