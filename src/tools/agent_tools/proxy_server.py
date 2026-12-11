"""The provider proxy's HTTP service.

The first path segment names the provider and is stripped before forwarding: a lane sets ANTHROPIC_BASE_URL to the
proxy's URL plus `/claude`. The host token is checked on every request against the tokens file as it is on disk, so a
revoke takes effect on a running server. The token's host must also be a row of the store's hosts table, read at most
every 30 seconds; a host the store no longer lists gets a 403. A request body is read by its Content-Length; a chunked
request is refused with a 411 and a bad Content-Length with a 400. `GET /health` answers each account's id and login
validity to a listed host's token, with the 401 and 403 a forwarded request gets. Only GET and POST are served, which
is all the model CLIs send. A refused request's body is read and discarded up to 16 MiB before the reply, so the
refusal is not lost to a connection reset; a larger one is answered and the connection closed. Once the upstream's
status line is sent, an upstream failure ends the stream there: the lane sees a truncated body, never a second
response written inside it. When the server has a recorder, each forwarded response's usage is metered after the
stream ends (`proxy_meter`); a failed record is logged, never a failed request.
"""

from __future__ import annotations

import http.client
import json
import sys
import time
import urllib.parse
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent_tools import proxy_hosts, proxy_meter, proxy_pick, proxy_tokens
from agent_tools.proxy_accounts import Account, AccountBook, accounts_for, credential_for_request
from agent_tools.proxy_inject import inject
from agent_tools.proxy_inject_gemini import CODE_ASSIST_PATH_PREFIX, accounts_for_path
from agent_tools.proxy_probe import HEALTH_PATH
from agent_tools.usage_window import DEFAULT_POLICY

_HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
    "upgrade",
})
_CHUNK = 64 * 1024
_REFUSED_BODY_CAP = 16 * 1024 * 1024  # a refused request's body is read and dropped up to this many bytes
_UPSTREAM_TIMEOUT_S = 600


@dataclass(frozen=True)
class Forward:
    url: str
    headers: dict[str, str]
    account_id: str = ""
    host: str = ""


@dataclass(frozen=True)
class Refusal:
    status: int
    message: str


def split_provider(path: str) -> tuple[str, str]:
    """("claude", "/v1/messages?x=1") for "/claude/v1/messages?x=1"; the rest keeps its query string."""
    route, _, query = path.partition("?")
    provider, slash, tail = route.lstrip("/").partition("/")
    rest = f"/{tail}" if slash else "/"
    return provider, f"{rest}?{query}" if query else rest


def bearer_of(headers: Mapping[str, str]) -> str | None:
    """The token in an `Authorization: Bearer <token>` header, whatever the case of the name or the scheme."""
    value = next((v for name, v in headers.items() if name.lower() == "authorization"), "")
    scheme, _, token = value.partition(" ")
    return token.strip() or None if scheme.lower() == "bearer" else None


def frame_chunk(data: bytes) -> bytes:
    """One chunk of a chunked body: its length in hex, the bytes, each line ended by CRLF."""
    return f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"


def request_body_length(headers: Mapping[str, str]) -> int | Refusal:
    """The request body's byte length: 0 when absent, a 411 for a chunked body, a 400 for a bad Content-Length."""
    lowered = {name.lower(): value for name, value in headers.items()}
    if "chunked" in lowered.get("transfer-encoding", "").lower():
        return Refusal(411, "chunked request bodies are not supported; send a Content-Length")
    raw = lowered.get("content-length", "0").strip()
    return int(raw) if raw.isascii() and raw.isdigit() else Refusal(400, f"bad Content-Length {raw!r}")


def drain_body(read: Callable[[int], bytes], length: int, cap: int) -> bool:
    """Discard up to `cap` bytes of a `length`-byte body; True when the whole body was consumed.

    A close with request bytes still unread makes the kernel send a TCP reset, which can reach the client before it
    has read the refusal. So a refused body is read and dropped, never held; past `cap` the caller closes instead."""
    left = min(length, cap)
    while left > 0:
        got = read(min(left, _CHUNK))
        if not got:
            return False
        left -= len(got)
    return length <= cap


def health_reply(
    headers: Mapping[str, str],
    entries: tuple[proxy_tokens.TokenEntry, ...],
    accounts: tuple[Account, ...],
    rows: Sequence[Mapping[str, object]],
    invalid_reason: Callable[[str], str | None],
) -> dict[str, object] | Refusal:
    """Each account's id, whether its login is valid and the reason when not, for a listed host's token.

    The 401 and 403 are `route_request`'s, so a probe can tell a token the proxy refuses from a proxy that is down.
    """
    token = bearer_of(headers)
    host = None if token is None else proxy_tokens.verify(entries, token)
    if host is None:
        return Refusal(401, "unknown or revoked host token")
    if not proxy_hosts.is_listed_host(host, rows):
        return Refusal(403, f"host {host} is not a listed lane host")
    return {"accounts": [
        {"id": a.id, "login_valid": invalid_reason(a.id) is None, "reason": invalid_reason(a.id)} for a in accounts
    ]}


def route_request(
    path: str,
    headers: Mapping[str, str],
    entries: tuple[proxy_tokens.TokenEntry, ...],
    accounts: tuple[Account, ...],
    upstream_override: str | None,
    rows: Sequence[Mapping[str, object]],
    resolve: Callable[[Account], Account | str] = lambda account: account,
    choose: Callable[[tuple[Account, ...]], Account | Refusal] = lambda candidates: candidates[0],
) -> Forward | Refusal:
    """Authenticate the host token, require its host among the store's hosts `rows`, and say where the request goes.

    `choose` picks one of the provider's accounts, or refuses the request (a 429 when every account is at its stop).

    `resolve` turns the chosen account into the credential to send: a refreshed login, or the reason it is invalid,
    which is a 503 and never a fall back to another account.
    """
    token = bearer_of(headers)
    host = None if token is None else proxy_tokens.verify(entries, token)
    if host is None:
        return Refusal(401, "unknown or revoked host token")
    if not proxy_hosts.is_listed_host(host, rows):
        return Refusal(403, f"host {host} is not a listed lane host")
    provider, rest = split_provider(path)
    candidates = accounts_for(accounts, provider)
    if not candidates:
        return Refusal(404, f"no account for provider {provider!r}")
    if provider == "gemini":
        candidates = accounts_for_path(candidates, rest)
        if not candidates:
            style = "code-assist (/v1internal), which needs an oauth" if rest.startswith(CODE_ASSIST_PATH_PREFIX) else "API, which needs an api_key"
            return Refusal(400, f"gemini path is {style} account; this proxy holds none")
    picked = choose(candidates)
    if isinstance(picked, Refusal):
        return picked
    chosen = resolve(picked)
    if isinstance(chosen, str):
        return Refusal(503, chosen)
    injected = inject(provider, chosen, headers)
    if injected is None:
        return Refusal(404, f"unknown provider {provider!r}")
    base, outgoing = injected
    return Forward(url=f"{(upstream_override or base).rstrip('/')}{rest}", headers=outgoing, account_id=chosen.id, host=host)


class ProxyServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self, address: tuple[str, int], book: AccountBook, tokens_path: Path, upstream_override: str | None,
        rows_source: Callable[[], list[dict[str, object]]], token_url_flag: str | None = None,
        recorder: Callable[[dict[str, str | int | float]], str | None] | None = None,
        spend_reader: Callable[[str, str], float | None] | None = None,
    ) -> None:
        """`recorder` writes one `proxy_usage` row after a response ends and returns the problem, or None.

        `spend_reader(account_id, since)` is the USD the meter holds for that account from `since` on, None when the
        store cannot say.
        """
        super().__init__(address, _Handler)
        self.recorder = recorder
        self.spend_reader = spend_reader
        self.book = book
        self.token_url_flag = token_url_flag
        self.tokens_path = tokens_path
        self.upstream_override = upstream_override
        self._rows_source = rows_source
        self._rows: list[dict[str, object]] = []
        self._rows_at: float | None = None

    def host_rows(self) -> list[dict[str, object]]:
        """The store's hosts rows, read again once the last read is 30 seconds old. An unreadable store gives no rows."""
        now = time.monotonic()
        if not proxy_hosts.rows_fresh(self._rows_at, now):
            self._rows, self._rows_at = self._rows_source(), now
        return self._rows


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: ProxyServer

    def _refuse(self, refusal: Refusal) -> None:
        body = json.dumps({"error": refusal.message}).encode("utf-8")
        self.send_response(refusal.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _health(self, entries: tuple[proxy_tokens.TokenEntry, ...], headers: dict[str, str]) -> None:
        book = self.server.book
        reply = health_reply(headers, entries, book.accounts(), self.server.host_rows(), book.invalid_reason)
        if isinstance(reply, Refusal):
            self._refuse(reply)
            return
        body = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _spent(self, account: Account, now: datetime) -> float | None:
        """Edge. What the meter holds for `account` in its current window. None when the meter cannot answer: the
        account is then refused (fail closed), because counting it as unspent would turn pacing off in an outage."""
        bounds = proxy_pick.window_bounds(account, now)
        reader = self.server.spend_reader
        if bounds is None or reader is None:
            return 0.0
        spent = reader(account.id, proxy_pick.since_text(bounds[0]))
        if spent is None:
            print(f"proxy: usage of {account.id} not readable; refusing its requests", file=sys.stderr, flush=True)
        return spent

    def _choose(self, candidates: tuple[Account, ...]) -> Account | Refusal:
        """Edge. The candidate with the most headroom, or a 429 naming the accounts that are at their stop."""
        now = datetime.now(UTC)
        picked, reason = proxy_pick.pick_account(candidates, {a.id: self._spent(a, now) for a in candidates}, DEFAULT_POLICY, now)
        return picked if picked is not None else Refusal(429, reason)

    def _handle(self) -> None:
        entries = proxy_tokens.load_tokens(self.server.tokens_path) or ()
        headers = dict(self.headers.items())
        if self.command == "GET" and self.path.partition("?")[0] == HEALTH_PATH:
            self._health(entries, headers)
            return
        book = self.server.book
        decision = route_request(
            self.path, headers, entries, book.accounts(), self.server.upstream_override, self.server.host_rows(),
            lambda account: credential_for_request(book, account, self.server.token_url_flag), self._choose,
        )
        length = request_body_length(headers)
        if isinstance(length, Refusal):
            self.close_connection = True  # the body is unread, so this connection cannot carry another request
            self._refuse(length)
            return
        if isinstance(decision, Refusal):
            drained = drain_body(self.rfile.read, length, _REFUSED_BODY_CAP)
            self.close_connection = self.close_connection or not drained  # past the cap the body stays unread: close
            self._refuse(decision)
            return
        body = self.rfile.read(length) if length else None
        sent = {name: value for name, value in decision.headers.items() if name.lower() not in _HOP_BY_HOP}
        target = urllib.parse.urlsplit(decision.url)
        connect = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        upstream = connect(target.netloc, timeout=_UPSTREAM_TIMEOUT_S)
        try:
            try:
                upstream.request(self.command, f"{target.path}?{target.query}" if target.query else target.path, body, sent)
                response = upstream.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                self._refuse(Refusal(502, f"upstream unreachable: {exc}"))  # nothing has gone to the lane yet
                return
            seen = self._stream(response)
        finally:
            upstream.close()
        self._record(decision, headers, body, response, seen)

    def _record(
        self, decision: Forward, headers: Mapping[str, str], body: bytes | None, response: http.client.HTTPResponse,
        seen: bytes,
    ) -> None:
        """Edge. Meter the finished response into the store; a failed write is logged and never reaches the lane."""
        recorder = self.server.recorder
        if recorder is None:
            return
        try:
            row = proxy_meter.build_row(
                uuid.uuid4().hex, decision.account_id, decision.host, proxy_meter.header_value(headers, proxy_meter.RUN_HEADER),
                proxy_meter.request_model(self.path, body),
                proxy_meter.usage_from_body(seen, response.getheader("Content-Encoding") or ""), response.status,
                datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            problem = recorder(row)
        except Exception as exc:  # metering must never fail a request that already went out
            problem = f"{type(exc).__name__}: {exc}"
        if problem:
            print(f"proxy: usage not recorded: {problem}", file=sys.stderr, flush=True)

    def _stream(self, response: http.client.HTTPResponse) -> bytes:
        """Send the upstream's status and headers, then its body chunk by chunk as each arrives, unchanged.

        Past the status line only body bytes may be written. An upstream failure ends the stream and a client failure
        ends the connection; either way the connection closes, so the lane sees a truncated body. Each chunk goes to
        the lane first and is copied into the meter after, so the meter never holds a chunk back; what is returned is
        the head and tail of the body the lane was sent.
        """
        tee = proxy_meter.BodyTee()
        self._send(response, tee)
        return tee.body()

    def _send(self, response: http.client.HTTPResponse, tee: proxy_meter.BodyTee) -> None:
        sized = response.getheader("Content-Length") is not None
        try:
            self.send_response(response.status, response.reason)
            for name, value in response.getheaders():
                if name.lower() not in _HOP_BY_HOP:
                    self.send_header(name, value)
            if not sized:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                try:
                    chunk = response.read1(_CHUNK)
                except (OSError, http.client.HTTPException):
                    self.close_connection = True
                    return
                if not chunk:
                    break
                self.wfile.write(chunk if sized else frame_chunk(chunk))
                self.wfile.flush()
                tee.add(chunk)
            if not sized:
                self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True

    do_GET = do_POST = _handle
