"""What the provider proxy meters: the usage a response reports, priced, as one `proxy_usage` row per request.

The lane and run come from one request header. Name: `x-cox-run` (`RUN_HEADER`). Value: `<lane>/<run id>`, split at the
first slash, so a run id may hold slashes. A request without the header, or with a value that is not that shape, is
recorded with lane and run `unknown`. The runner side that sets the header is a separate task.

Pure functions take bytes and mappings and return values. `BodyTee` is the one mutable piece: the server feeds it each
chunk after the chunk is written to the lane, so metering never delays the stream. The write to the store is the
server's edge (`proxy_server`), wired by `cli_proxy`.

Prices are list prices per million tokens, an estimate: cache tokens count as plain input.
"""

from __future__ import annotations

import gzip
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

RUN_HEADER = "x-cox-run"
UNKNOWN = "unknown"

# (input, output) USD per million tokens by model family, longest key matched first. An unknown model is priced at the
# highest of each column.
_RATES: tuple[tuple[str, tuple[float, float]], ...] = (
    ("flash-lite", (0.10, 0.40)),
    ("flash", (0.30, 2.50)),
    ("pro", (1.25, 10.00)),
    ("haiku", (1.00, 5.00)),
    ("sonnet", (3.00, 15.00)),
    ("opus", (15.00, 75.00)),
)
_HIGHEST = (max(i for _, (i, _) in _RATES), max(o for _, (_, o) in _RATES))
_PER = 1_000_000
_KEEP = 4 * 1024 * 1024  # bytes kept from each end of a body; the usage events sit at both ends of a stream


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int
    output_tokens: int


class BodyTee:
    """The head and tail of a body fed to it chunk by chunk, each at most `_KEEP` bytes."""

    def __init__(self) -> None:
        self._head = bytearray()
        self._tail = bytearray()

    def add(self, chunk: bytes) -> None:
        room = _KEEP - len(self._head)
        self._head += chunk[:room]
        self._tail += chunk[room:]
        if len(self._tail) > _KEEP:
            del self._tail[: len(self._tail) - _KEEP]

    def body(self) -> bytes:
        return bytes(self._head + self._tail)


def lane_and_run(value: str | None) -> tuple[str, str]:
    """("lane", "run") for `lane/run`; ("unknown", "unknown") for a missing header or any other shape."""
    lane, slash, run = (value or "").strip().partition("/")
    return (lane, run) if slash and lane and run else (UNKNOWN, UNKNOWN)


def header_value(headers: Mapping[str, str], name: str) -> str | None:
    """`name`'s value whatever the case of the header's name."""
    return next((v for k, v in headers.items() if k.lower() == name), None)


def price_tokens(model: str, input_tokens: int, output_tokens: int) -> float:
    """USD for the tokens at the model family's rate, to six places; an unknown model at the highest rate."""
    name = model.lower()
    rate_in, rate_out = next((r for family, r in _RATES if family in name), _HIGHEST)
    return round((input_tokens * rate_in + output_tokens * rate_out) / _PER, 6)


def request_model(path: str, body: bytes | None) -> str:
    """The model a request names: its JSON body's `model`, else the `models/<name>` of a Gemini path, else unknown."""
    try:
        named = json.loads(body or b"")
    except ValueError:
        named = None
    if isinstance(named, dict) and isinstance(named.get("model"), str) and named["model"]:
        return str(named["model"])
    found = re.search(r"/models/([^/:?]+)", path)
    return found.group(1) if found else UNKNOWN


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _usage_of(event: Mapping[str, object]) -> dict[str, object]:
    """The usage fields one JSON event carries, whichever provider shape it is: Claude's `usage` (top level or in
    `message`), Gemini's `usageMetadata` (top level or in code-assist's `response`)."""
    inner = event.get("message") if isinstance(event.get("message"), dict) else event.get("response")
    scopes = [event, *([inner] if isinstance(inner, dict) else [])]
    found: dict[str, object] = {}
    for scope in scopes:
        usage = scope.get("usage")
        if isinstance(usage, dict):
            found["claude"] = usage
        meta = scope.get("usageMetadata")
        if isinstance(meta, dict):
            found["gemini"] = meta
        model = scope.get("model") or scope.get("modelVersion")
        if isinstance(model, str) and model:
            found["model"] = model
    return found


def _events(text: str) -> list[dict[str, object]]:
    """The JSON objects a body holds: the body itself, an array of them, or the `data:` lines of an event stream."""
    try:
        whole = json.loads(text)
    except ValueError:
        whole = None
    if isinstance(whole, dict):
        return [whole]
    if isinstance(whole, list):
        return [e for e in whole if isinstance(e, dict)]
    out: list[dict[str, object]] = []
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                event = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(event, dict):
                out.append(event)
    return out


def usage_from_body(body: bytes, content_encoding: str = "") -> Usage | None:
    """The model and token counts a response body reports; None when it reports none.

    Claude: `usage.input_tokens` and `usage.output_tokens`, cache tokens counted as input. Gemini:
    `usageMetadata.promptTokenCount`, and `candidatesTokenCount` plus `thoughtsTokenCount` as output. In a stream the
    last event that carries a field wins, which is how Claude's `message_start` (input) and last `message_delta`
    (output, cumulative) combine.
    """
    if content_encoding.lower() == "gzip":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError):
            return None
    model = ""
    tokens: dict[str, int | None] = {"input": None, "output": None}
    for event in _events(body.decode("utf-8", errors="replace")):
        found = _usage_of(event)
        model = str(found.get("model", model))
        claude, gemini = found.get("claude"), found.get("gemini")
        if isinstance(claude, dict):
            if any(k in claude for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")):
                tokens["input"] = sum(_int(claude.get(k)) for k in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            if "output_tokens" in claude:
                tokens["output"] = _int(claude.get("output_tokens"))
        if isinstance(gemini, dict):
            if "promptTokenCount" in gemini:
                tokens["input"] = _int(gemini.get("promptTokenCount"))
            if "candidatesTokenCount" in gemini or "thoughtsTokenCount" in gemini:
                tokens["output"] = _int(gemini.get("candidatesTokenCount")) + _int(gemini.get("thoughtsTokenCount"))
    if tokens["input"] is None and tokens["output"] is None:
        return None
    return Usage(model, tokens["input"] or 0, tokens["output"] or 0)


def build_row(
    key: str, account_id: str, host: str, run_header: str | None, model: str, usage: Usage | None, status: int,
    used_at: str,
) -> dict[str, str | int | float]:
    """One `proxy_usage` row. `model` is the request's, used when the response names none; no usage is zero tokens."""
    lane, run = lane_and_run(run_header)
    seen = usage or Usage("", 0, 0)
    named = seen.model or model
    return {
        "key": key, "account_id": account_id, "host": host, "lane": lane, "run_id": run, "model": named,
        "input_tokens": seen.input_tokens, "output_tokens": seen.output_tokens, "status": status,
        "spend_usd": price_tokens(named, seen.input_tokens, seen.output_tokens), "used_at": used_at,
    }


def _sum_spend(rows: Sequence[Mapping[str, object]], account_id: str, since: str, until: str) -> float:
    """USD an account spent in `[since, until)`; times are `...Z` UTC seconds, which order as text."""
    return round(sum(
        float(str(r["spend_usd"])) for r in rows
        if r["account_id"] == account_id and since <= str(r["used_at"]) < until
    ), 6)
