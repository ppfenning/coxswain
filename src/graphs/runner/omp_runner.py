"""Runs read-only nodes as headless oh-my-pi sessions (`omp -p`), one subprocess per node.

omp has no json-schema flag. The prompt carries the schema as text, the answer is the JSON object in the final
assistant message of the `--mode json` stream, and a reply that fails the schema is asked for once more with the
validation errors appended, then refused. The schema check is the one the API runners use (`runner.schema_answer`).

Only read-only roles run here. A role whose profile grants a write tool is refused before any call: write seats
arrive in a later phase. Each call records the tokens and dollars its stream reports, priced from the profile's
`prices` when omp reports tokens and no cost, and whether it stands. `trace_dir`, when set, gets one trace file per
`run`, a line per event as it arrives. The stream is read line by line while the child runs. After each `message_end`
the cost so far, plus the cost of earlier calls in the same `run`, is checked against `budget_usd`: past it, the child
is terminated, then killed after a grace period, and the node fails. A `threading.Timer` does the same at `timeout`.
A stop reaches the direct child only; a process another tool spawned under it is not stopped, and no later phase is
named to build that.

The pure core (argv, stream parsing, usage, bound check, trace lines, answer shaping) is separate from the one edge,
`OmpRunner.run`.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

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
from runner.antigravity_runner import MAX_PROMPT_BYTES, WRITE_TOOLS, agy_prompt, prompt_fits
from runner.decision_log import RouterDecision, to_row
from runner.pricing import price_call
from runner.protocol import NodeResult, RunnerError
from runner.schema_answer import retry_prompt, schema_instruction, shape_answer
from runner.tier_resolution import CLASSES, TIERS, Hints, resolve, to_class, to_tier

__all__ = [
    "KILL_GRACE_S",
    "OmpRunner",
    "bound_breach",
    "breach_message",
    "omp_argv",
    "omp_final_text",
    "omp_result_line",
    "omp_tools",
    "omp_trace_line",
    "omp_usage",
    "shape_object",
    "write_refusal",
]

PROVIDER = "omp"

# The profile's tool vocabulary is Claude Code's; omp's names are lowercase. A name not here is not passed on.
OMP_TOOLS = {"Read": "read", "Grep": "grep", "Glob": "glob"}
# Each of these keeps omp from loading anything of the user's or the repo's beyond the read tools.
ISOLATION_FLAGS = ("--no-session", "--no-skills", "--no-rules", "--no-context-files", "--no-extensions")
# Seconds a child gets between `terminate` and `kill` once a bound is passed.
KILL_GRACE_S = 5.0


# ── pure core ────────────────────────────────────────────────────────────────


def omp_tools(tools: Sequence[str]) -> list[str]:
    """Pure. The omp names of the read tools in `tools`, in order, each once. Any other name is dropped."""
    return list(dict.fromkeys(OMP_TOOLS[t] for t in tools if t in OMP_TOOLS))


def omp_argv(
    command: str,
    prompt: str,
    *,
    model: str,
    thinking: str,
    cwd: str,
    tools: Sequence[str],
    profile: str | None = None,
) -> list[str]:
    """Pure. One read-only `omp -p` call: json stream, the profile when named, no tool but the read ones, no session."""
    return [
        command, "-p", prompt, "--mode", "json",
        *(["--profile", profile] if profile else []),
        "--model", model,
        "--thinking", thinking,
        "--cwd", cwd,
        "--no-tools",
        *(["--tools", ",".join(omp_tools(tools))] if omp_tools(tools) else []),
        *ISOLATION_FLAGS,
    ]


def write_refusal(role: str, tools: Sequence[str]) -> str | None:
    """Pure. Why `role` may not run here, or None: a granted write tool needs a sandbox a later phase builds."""
    writes = sorted(set(tools) & WRITE_TOOLS)
    if not writes:
        return None
    return (
        f"node '{role}' is granted write tools ({', '.join(writes)}) and the omp runner runs read-only roles only: "
        "write seats arrive in a later phase"
    )


def _assistant_text(message: object) -> str | None:
    """The text of an assistant message whose content is a string or a list of text blocks, else None."""
    if not isinstance(message, Mapping) or message.get("role") != "assistant":
        return None
    content = message.get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
    text = "".join(b["text"] for b in blocks if isinstance(b, Mapping) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return text or None


def _event(line: str) -> Mapping[str, Any]:
    try:
        parsed = json.loads(line)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, Mapping) else {}


def omp_final_text(stdout: str) -> str | None:
    """Pure. The text of the last assistant message in the NDJSON stream, else None. Blank and bad lines are skipped.

    A message is an event's `message` or one of an event's `messages`, so a closing event that repeats the
    whole conversation still ends on the final answer.
    """
    texts = [
        text
        for event in map(_event, stdout.splitlines())
        for message in [event.get("message"), *(event["messages"] if isinstance(event.get("messages"), list) else [])]
        if (text := _assistant_text(message)) is not None
    ]
    return texts[-1] if texts else None


def _tokens(usage: Mapping[str, Any], *keys: str) -> int:
    """The first of `keys` that holds a number in `usage`, as an int; 0 when none does."""
    return next((int(usage[k]) for k in keys if isinstance(usage.get(k), (int, float))), 0)


def _message_cost(usage: Mapping[str, Any], prices: Mapping[str, Any], model: str) -> float:
    """The `cost.total` omp reported for one message, else the profile's price for its tokens, else 0.0."""
    if reported := _reported_cost(usage):
        return reported
    priced = price_call(
        dict(prices), model, _tokens(usage, "input"), _tokens(usage, "output"),
        _tokens(usage, "cacheWrite"), _tokens(usage, "cacheRead"),
    )
    return priced or 0.0


def omp_usage(stdout: str, prices: Mapping[str, Any] | None = None, model: str = "") -> dict[str, float | int]:
    """Pure. Tokens and dollars summed over the assistant `message_end` events in the NDJSON stream.

    A message that reports tokens and no cost is priced from `prices[model]`, the profile's `prices`; an unpriced
    model adds 0.0. Thinking tokens are counted and not priced again: providers bill them inside `output`.
    unknown: omp's field names are read as pi-ai's: `message.usage` holds `input`, `output`, `cacheRead`,
    `cacheWrite` and `cost.total`, and the thinking count is `reasoning`, else `thinking`. A closing event that
    repeats the conversation is not counted twice.
    """
    usages = [
        message["usage"]
        for event in map(_event, stdout.splitlines())
        if event.get("type") == "message_end"
        for message in [event.get("message")]
        if isinstance(message, Mapping) and message.get("role") == "assistant" and isinstance(message.get("usage"), Mapping)
    ]

    def total(*keys: str) -> int:
        return sum(_tokens(u, *keys) for u in usages)

    return {
        "input_tokens": total("input"),
        "output_tokens": total("output"),
        "cache_read_tokens": total("cacheRead"),
        "cache_write_tokens": total("cacheWrite"),
        "thinking_tokens": total("reasoning", "thinking"),
        "cost_usd": sum(_message_cost(u, prices or {}, model) for u in usages),
    }


def unpriced_message(stdout: str, prices: Mapping[str, Any], model: str) -> bool:
    """Pure. True when an assistant message used tokens, reported no cost and `model` has no entry in `prices`.

    Such a message adds 0.0 to `omp_usage`, so a budget could never trip on it.
    """
    return model not in prices and any(
        not _reported_cost(message["usage"]) and _used_tokens(message["usage"])
        for event in map(_event, stdout.splitlines())
        if event.get("type") == "message_end"
        for message in [event.get("message")]
        if isinstance(message, Mapping) and message.get("role") == "assistant" and isinstance(message.get("usage"), Mapping)
    )


def _reported_cost(usage: Mapping[str, Any]) -> float:
    cost = usage.get("cost")
    return float(cost.get("total") or 0.0) if isinstance(cost, Mapping) else 0.0


def _used_tokens(usage: Mapping[str, Any]) -> int:
    return sum(_tokens(usage, key) for key in ("input", "output", "cacheRead", "cacheWrite"))


def bound_breach(
    usage: Mapping[str, Any],
    elapsed_s: float,
    *,
    timeout: float | None,
    budget_usd: float | None,
    spent: float = 0.0,
) -> dict[str, Any] | None:
    """Pure. None while within bounds, else the bound passed, its limit and the totals reached. Never raises.

    `spent` is the cost of earlier calls in the same run and counts toward `budget_usd`. When both bounds are past,
    the budget is the one reported.
    """
    reached = {**usage, "cost_usd": spent + float(usage.get("cost_usd") or 0.0)}
    if budget_usd is not None and reached["cost_usd"] > budget_usd:
        return {"bound": "budget_usd", "limit": budget_usd, "elapsed_s": elapsed_s, "usage": reached}
    if timeout is not None and elapsed_s >= timeout:
        return {"bound": "timeout", "limit": timeout, "elapsed_s": elapsed_s, "usage": reached}
    return None


def breach_message(role: str, breach: Mapping[str, Any]) -> str:
    """Pure. The error text for a `bound_breach`: the bound, its limit and the totals reached."""
    usage = breach["usage"]
    cost = float(usage.get("cost_usd") or 0.0)
    totals = (
        f"input {usage.get('input_tokens', 0)}, output {usage.get('output_tokens', 0)}, "
        f"cache read {usage.get('cache_read_tokens', 0)}, thinking {usage.get('thinking_tokens', 0)} tokens, ${cost:.4f}"
    )
    if breach["bound"] == "budget_usd":
        return f"node '{role}' cost ${cost:.4f}, over its budget of ${breach['limit']:.4f} (bound budget_usd; reached {totals})"
    return f"node '{role}' did not finish within {breach['limit']:g}s (bound timeout; reached {totals})"


def unpriced_message_error(role: str, model: str, budget_usd: float) -> str:
    """Pure. The error text when a budgeted call reports no cost and the profile has no price for its model."""
    return (
        f"node '{role}' has a ${budget_usd:.4f} budget but model '{model}' reported no cost and has no price in the "
        "provider profile, so omp could not hold it to the budget"
    )


def _role(event: Mapping[str, Any]) -> str:
    message = event.get("message")
    return str(message.get("role") or "") if isinstance(message, Mapping) else ""


def omp_trace_line(event: Mapping[str, Any]) -> str | None:
    """Pure. One short JSON line naming `event`'s type and, for a message, its role; None for an empty event."""
    if not event:
        return None
    return json.dumps({"type": str(event.get("type") or "event"), "subtype": _role(event)})


def omp_result_line(usage: Mapping[str, Any], ok: bool) -> str:
    """Pure. The closing `type: result` line a trace reader totals from."""
    return json.dumps(
        {
            "type": "result", "subtype": "success" if ok else "error", "is_error": not ok,
            "total_cost_usd": usage.get("cost_usd", 0.0), "usage": dict(usage),
        }
    )


def shape_object(text: str, schema: Mapping[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """Pure. The JSON object in `text` and no errors, or None and why it fails `schema`."""
    found, errors = shape_answer(text, dict(schema))
    if errors:
        return None, errors
    if isinstance(found, dict):
        return found, []
    return None, ["$: the reply is not a JSON object"]


# ── edge ─────────────────────────────────────────────────────────────────────


def _stop(proc: subprocess.Popen[str], grace: float) -> None:
    """Terminate `proc`, then kill it when it is still running after `grace` seconds. A no-op once it has exited."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        proc.kill()


class OmpRunner:
    """Runs read-only nodes as headless `omp -p` sessions."""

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
        kill_grace: float = KILL_GRACE_S,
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
        self.command = str(self.profile.get("command") or "omp")
        # `profile` is the provider's identity in every shipped yaml; the omp profile to run under is its own key.
        self.omp_profile = str(self.profile["omp_profile"]) if self.profile.get("omp_profile") else None
        self.cwd = Path(cwd).expanduser().resolve() if cwd else Path.cwd()
        self.repo_dir: Path | None = Path(repo_dir).expanduser().resolve() if repo_dir else None
        self.timeout = timeout
        self.kill_grace = kill_grace
        self.prices: dict[str, Any] = dict(self.profile.get("prices") or {})
        self.trace_dir: Path | None = Path(trace_dir).expanduser() if trace_dir else None
        self.calls: list[dict[str, Any]] = []
        self._traces: dict[str, int] = {}
        self._lock = threading.Lock()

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

    def _finish(
        self, call: Mapping[str, Any], stdouts: Sequence[str], ok: bool, trace: Path | None
    ) -> dict[str, Any]:
        """`call` with the usage the streams report, whether it stands, and the trace file once a child has run.

        `_ask` has written an event line per line read; this closes the file with its result line.
        """
        usage = omp_usage("\n".join(stdouts), self.prices, str(call["model"]))
        finished: dict[str, Any] = {**call, "usage": usage, "cost_usd": usage["cost_usd"], "standing": ok}
        if trace is not None and stdouts:
            trace.parent.mkdir(parents=True, exist_ok=True)
            with trace.open("a", encoding="utf-8") as out:
                out.write(omp_result_line(usage, ok) + "\n")
            finished["trace"] = str(trace)
        return finished

    def _record(self, call: Mapping[str, Any], decision: Mapping[str, Any] | None) -> None:
        with self._lock:
            self.calls.append({**call, "decision": decision} if decision is not None else dict(call))

    def _ask(
        self,
        role: str,
        prompt: str,
        argv_of: Callable[[str], list[str]],
        workdir: Path,
        budget_usd: float | None,
        spent: float,
        sink: list[str],
        *,
        model: str,
        trace: Path | None,
    ) -> str:
        """One subprocess: its final assistant text, or a RunnerError saying why there is none.

        The stream is read as it arrives, and each event's trace line is appended to `trace` when it is set. The child
        is terminated, then killed after `kill_grace`, when the cost so far plus `spent` passes `budget_usd` or when
        `timeout` runs out. Whatever stream was read, whole or cut short, is appended to `sink`.
        """
        if not prompt_fits(prompt, MAX_PROMPT_BYTES):
            raise RunnerError(f"node '{role}': prompt is over {MAX_PROMPT_BYTES} bytes, more than one argv string holds")
        try:
            proc = subprocess.Popen(
                argv_of(prompt), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=workdir,
                env=dict(os.environ),
            )
        except FileNotFoundError as exc:
            raise RunnerError(f"'{self.command}' not found; is oh-my-pi installed and on PATH?") from exc
        started = time.monotonic()
        lines: list[str] = []
        errors: list[str] = []
        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            _stop(proc, self.kill_grace)

        timer = threading.Timer(self.timeout, expire)
        timer.daemon = True
        # stderr is drained on its own thread so a child that fills the pipe is not left blocked.
        drain = threading.Thread(target=lambda: errors.append(proc.stderr.read() if proc.stderr else ""), daemon=True)
        timer.start()
        drain.start()
        trace_out = None
        try:
            if trace is not None:
                trace.parent.mkdir(parents=True, exist_ok=True)
                trace_out = trace.open("a", encoding="utf-8")
            for line in proc.stdout or ():
                lines.append(line)
                event = _event(line)
                if trace_out is not None and (traced := omp_trace_line(event)) is not None:
                    trace_out.write(traced + "\n")
                    trace_out.flush()
                if event.get("type") != "message_end":
                    continue
                breach = bound_breach(
                    omp_usage("".join(lines), self.prices, model), time.monotonic() - started,
                    timeout=None, budget_usd=budget_usd, spent=spent,
                )
                if breach is not None:
                    raise RunnerError(breach_message(role, breach))
                if budget_usd is not None and unpriced_message("".join(lines), self.prices, model):
                    raise RunnerError(unpriced_message_error(role, model, budget_usd))
            proc.wait()
        finally:
            timer.cancel()
            _stop(proc, self.kill_grace)
            proc.wait()
            drain.join()
            if trace_out is not None:
                trace_out.close()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            sink.append("".join(lines))
        stream = "".join(lines)
        if timed_out.is_set():
            timeout_breach = bound_breach(
                omp_usage(stream, self.prices, model), time.monotonic() - started,
                timeout=self.timeout, budget_usd=None, spent=spent,
            )
            if timeout_breach is not None:
                raise RunnerError(breach_message(role, timeout_breach))
        text = omp_final_text(stream)
        if proc.returncode != 0 or text is None:
            said = str("".join(errors) or stream)[-800:]
            raise RunnerError(f"node '{role}' failed in omp (exit {proc.returncode}): {said}")
        return text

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
        # `thread` is ignored: omp sessions are not resumed (`--no-session`). `budget_usd` is never sent to omp; `_ask`
        # checks the summed cost against it after each `message_end` and kills the child past it.
        tools = self.tools.get(role, [])
        refusal = write_refusal(role, tools)
        if refusal:
            raise RunnerError(refusal)
        requested_tier = tier or DEFAULT_TIER
        if to_class(requested_tier) is None:
            raise RunnerError(f"node '{role}' asked for tier '{requested_tier}'; the tiers are {', '.join(TIERS)} or a class")
        resolution = _as_caller(resolve(role, hints, self.tier_overrides, self.profile_defaults, requested_tier, self.floor))
        model = self._model_for(resolution.tier, resolution.chosen_class)
        thinking = self.effort.get(resolution.chosen_class or "") or self.effort.get(to_tier(resolution.tier), "high")
        workdir = self.repo_dir or self.cwd
        asked = f"{self.full_prompt(role, prompt, context)}\n\n{schema_instruction(dict(schema))}"

        def argv_of(text: str) -> list[str]:
            return omp_argv(
                self.command, text, model=model, thinking=thinking, cwd=str(workdir), tools=tools, profile=self.omp_profile
            )

        decision = _decision(
            role=role, requested_tier=requested_tier, resolution=resolution, model_id=model, effort=thinking,
            budget_usd=budget_usd, task=task,
            router_decision=router_decision if self.router_mode in ("shadow", "on") else None,
        )
        call: dict[str, Any] = {
            "id": str(uuid.uuid4()), "role": role, "provider": PROVIDER, "task_id": task,
            "tier": resolution.tier, "model": model, "tools": list(tools),
        }
        if wait_if_paused is not None:
            wait_if_paused()
        stdouts: list[str] = []
        # One trace file per `run`: a retry appends to it.
        trace = self._trace_path(role) if self.trace_dir is not None else None

        def ask(text: str) -> str:
            spent = float(omp_usage("\n".join(stdouts), self.prices, model)["cost_usd"])
            return self._ask(role, text, argv_of, workdir, budget_usd, spent, stdouts, model=model, trace=trace)

        try:
            first = ask(asked)
            data, errors = shape_object(first, schema)
            if data is None:
                second = ask(retry_prompt(asked, first, errors))
                data, errors = shape_object(second, schema)
        except RunnerError:
            self._record(self._finish(call, stdouts, False, trace), None)
            raise
        if data is None:
            self._record(self._finish(call, stdouts, False, trace), None)
            raise RunnerError(f"node '{role}' returned no answer that fits the schema after one retry: {'; '.join(errors)}")
        finished = self._finish(call, stdouts, True, trace)
        self._record(finished, to_row(decision))
        answer = NodeResult(data)
        answer.decision = decision
        return answer
