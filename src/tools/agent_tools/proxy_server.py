"""The provider proxy's HTTP service.

The first path segment names the provider and is stripped before forwarding: a lane sets ANTHROPIC_BASE_URL to the
proxy's URL plus `/claude`. The host token is checked on every request against the tokens file as it is on disk, so a
revoke takes effect on a running server. A request body is read by its Content-Length.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent_tools import proxy_tokens
from agent_tools.proxy_accounts import Account, accounts_for
from agent_tools.proxy_inject import inject

_HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
    "upgrade",
})
_NO_BODY_STATUSES = frozenset({204, 304})
_CHUNK = 64 * 1024
_UPSTREAM_TIMEOUT_S = 600


@dataclass(frozen=True)
class Forward:
    url: str
    headers: dict[str, str]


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


def route_request(
    path: str,
    headers: Mapping[str, str],
    entries: tuple[proxy_tokens.TokenEntry, ...],
    accounts: tuple[Account, ...],
    upstream_override: str | None,
) -> Forward | Refusal:
    """Authenticate the host token, pick the provider's first account, and say where the request goes and with what."""
    token = bearer_of(headers)
    if token is None or proxy_tokens.verify(entries, token) is None:
        return Refusal(401, "unknown or revoked host token")
    provider, rest = split_provider(path)
    candidates = accounts_for(accounts, provider)
    if not candidates:
        return Refusal(404, f"no account for provider {provider!r}")
    injected = inject(provider, candidates[0], headers)
    if injected is None:
        return Refusal(404, f"unknown provider {provider!r}")
    base, outgoing = injected
    return Forward(url=f"{(upstream_override or base).rstrip('/')}{rest}", headers=outgoing)


class ProxyServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self, address: tuple[str, int], accounts: tuple[Account, ...], tokens_path: Path, upstream_override: str | None,
    ) -> None:
        super().__init__(address, _Handler)
        self.accounts = accounts
        self.tokens_path = tokens_path
        self.upstream_override = upstream_override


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

    def _handle(self) -> None:
        entries = proxy_tokens.load_tokens(self.server.tokens_path) or ()
        headers = dict(self.headers.items())
        decision = route_request(self.path, headers, entries, self.server.accounts, self.server.upstream_override)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        if isinstance(decision, Refusal):
            self._refuse(decision)
            return
        sent = {name: value for name, value in decision.headers.items() if name.lower() not in _HOP_BY_HOP}
        target = urllib.parse.urlsplit(decision.url)
        connect = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        upstream = connect(target.netloc, timeout=_UPSTREAM_TIMEOUT_S)
        try:
            upstream.request(self.command, f"{target.path}?{target.query}" if target.query else target.path, body, sent)
            self._stream(upstream.getresponse())
        except OSError as exc:
            self._refuse(Refusal(502, f"upstream unreachable: {exc}"))
        finally:
            upstream.close()

    def _stream(self, response: http.client.HTTPResponse) -> None:
        """Send the upstream's status and headers, then its body chunk by chunk as each arrives, unchanged."""
        sized = response.getheader("Content-Length") is not None
        has_body = self.command != "HEAD" and response.status not in _NO_BODY_STATUSES
        self.send_response(response.status, response.reason)
        for name, value in response.getheaders():
            if name.lower() not in _HOP_BY_HOP:
                self.send_header(name, value)
        if has_body and not sized:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        if not has_body:
            return
        try:
            while chunk := response.read1(_CHUNK):
                self.wfile.write(chunk if sized else frame_chunk(chunk))
                self.wfile.flush()
            if not sized:
                self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _handle


def make_server(
    accounts: tuple[Account, ...], tokens_path: Path, upstream_override: str | None, host: str, port: int,
) -> ProxyServer:
    return ProxyServer((host, port), accounts, tokens_path, upstream_override)
