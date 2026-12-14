"""`cox proxy serve`, `enroll` and `revoke`, run as the installed command against a fake upstream on a loopback port.

A request carrying an enrolled host's token reaches the upstream with the account's credential and not the host token,
with no provider login in the environment; the upstream's streamed body arrives chunk by chunk and unchanged; after
a revoke the same request is a 401 that never reaches the upstream.
"""

from __future__ import annotations

import http.client
import json
import os
import select
import socket
import subprocess
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHUNKS = [b"event: message_start\ndata: {}\n\n", b"event: content\ndata: {\"text\": \"hi\"}\n\n", b"event: stop\ndata: {}\n\n"]
SECRET = "sk-fake-account-key-a"
OAUTH_SECRET = "fake-oauth-token-b"
READY_TIMEOUT_S = 60
BODY = b'{"model": "fake", "stream": true}'
USAGE = {"model": "claude-sonnet-4-5", "usage": {"input_tokens": 1000, "output_tokens": 500}}


class FakeUpstream:
    """Records every request, and streams CHUNKS as chunked encoding, holding the second back until `release` is set."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.release = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                owner.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if self.path == "/v1/truncate":  # the first chunk, then the connection drops with the body unfinished
                    self.wfile.write(f"{len(CHUNKS[0]):x}\r\n".encode() + CHUNKS[0] + b"\r\n")
                    self.wfile.flush()
                    self.close_connection = True
                    return
                for number, chunk in enumerate(CHUNKS):
                    if number == 1:
                        owner.release.wait(timeout=20)
                    self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"


@contextmanager
def _fake_upstream():
    upstream = FakeUpstream()
    try:
        yield upstream
    finally:
        upstream.release.set()
        upstream.server.shutdown()
        upstream.server.server_close()


@contextmanager
def usage_upstream():
    """A loopback upstream that answers 200 with USAGE; yields its URL and the `x-api-key` of each request it served."""
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            hits.append(self.headers.get("x-api-key", ""))
            body = json.dumps(USAGE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", hits
    finally:
        server.shutdown()
        server.server_close()


def without_login(env: dict[str, str], *also: str) -> dict[str, str]:
    """`env` without any provider login, and without the variables starting with one of `also`."""
    return {k: v for k, v in env.items() if not k.startswith(("ANTHROPIC", "CLAUDE", *also))}


def _env(install, home: Path) -> dict[str, str]:
    """The sandboxed environment with a home of its own and no provider login of any kind."""
    return {**without_login(install.env), "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}


def _cox(install, env: dict[str, str], *args: str, cwd: Path | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(install.cox), *args], env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)


def write_accounts(tmp_path: Path, accounts: list[dict], mode: int = 0o600) -> Path:
    """`tmp_path/accounts.json` holding `accounts`, at `mode`."""
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": accounts}), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _accounts_file(tmp_path: Path, mode: int, *, oauth_first: bool = False) -> Path:
    accounts = [
        {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": SECRET},
        {"id": "claude-b", "provider": "claude", "kind": "oauth", "access_token": OAUTH_SECRET},
    ]
    return write_accounts(tmp_path, accounts[::-1] if oauth_first else accounts, mode)


def store_host(sandbox, *args: str) -> subprocess.CompletedProcess[str]:
    """`store_cli host <args>` against the sandbox store; the exit code is asserted."""
    done = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", *args)
    assert done.returncode == 0, done.stdout + done.stderr
    return done


def upsert_host(sandbox, name: str) -> None:
    store_host(sandbox, "upsert", name, "--ssh", name, "--capacity", "1", "--by", "smoke")


def listed_env(sandbox) -> dict[str, str]:
    """The sandbox's environment without any provider login, with host-a listed in its store's hosts table."""
    upsert_host(sandbox, "host-a")
    return without_login(sandbox.env)


def _enroll(sandbox, env: dict[str, str], tokens: Path) -> str:
    enrolled = _cox(sandbox.install, env, "proxy", "enroll", "host-a", "--tokens", str(tokens), "--host-store", sandbox.store_url)
    assert enrolled.returncode == 0, enrolled.stderr
    return enrolled.stdout.strip()


@contextmanager
def _serving(install, env, accounts: Path, tokens: Path, upstream_url: str | None = None, *, token_url: str | None = None,
             cwd: Path | None = None):
    """`cox proxy serve` on a free loopback port; yields that port once the command says it is listening."""
    upstream = ["--upstream", upstream_url] if upstream_url else []
    refresh = ["--token-url", token_url] if token_url else []
    proc = subprocess.Popen(
        [str(install.cox), "proxy", "serve", "--accounts", str(accounts), "--tokens", str(tokens), "--port", "0",
         *upstream, *refresh],
        env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        ready, _, _ = select.select([proc.stdout], [], [], READY_TIMEOUT_S)
        line = proc.stdout.readline() if ready else ""
        assert line.startswith("proxy: listening on http://127.0.0.1:"), f"no listening line: {line!r} {proc.poll()}"
        yield int(line.rsplit(":", 1)[1])
    finally:
        proc.terminate()
        proc.wait(timeout=10)


MODEL_BODY = b'{"model": "claude-sonnet-4-5"}'
CLAUDE_PATH = "/claude/v1/messages"
CLAUDE_HEADERS = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}


def _post(port: int, token: str, path: str = CLAUDE_PATH, body: bytes = BODY, headers: dict[str, str] | None = None) -> http.client.HTTPResponse:
    """POST `body` to the proxy at `path` with the host's bearer token and `headers` (a Claude request's by default)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("POST", path, body, {"Authorization": f"Bearer {token}", **(CLAUDE_HEADERS if headers is None else headers)})
    return conn.getresponse()


def test_a_enrolled_host_reaches_the_upstream_with_the_account_credential_and_a_revoked_one_does_not(sandbox, tmp_path):
    install, env, tokens = sandbox.install, listed_env(sandbox), tmp_path / "tokens.json"
    enrolled = _cox(install, env, "proxy", "enroll", "host-a", "--tokens", str(tokens), "--host-store", sandbox.store_url)
    assert enrolled.returncode == 0, enrolled.stderr
    token = enrolled.stdout.strip()
    assert len(bytes.fromhex(token)) >= 32 and token not in tokens.read_text(encoding="utf-8")
    assert oct(tokens.stat().st_mode & 0o777) == "0o600"
    with _fake_upstream() as upstream, _serving(install, env, _accounts_file(tmp_path, 0o600), tokens, upstream.url) as port:
        response = _post(port, token)
        assert response.status == 200
        first = response.read1(65536)
        assert first == CHUNKS[0], first  # arrived while the upstream still held the rest back
        upstream.release.set()
        assert first + response.read() == b"".join(CHUNKS)
        seen = upstream.requests[0]
        assert seen["path"] == "/v1/messages" and seen["body"] == BODY
        assert seen["headers"]["x-api-key"] == SECRET
        assert "authorization" not in seen["headers"] and token not in json.dumps(seen["headers"])
        revoked = _cox(install, env, "proxy", "revoke", "host-a", "--tokens", str(tokens))
        assert revoked.returncode == 0, revoked.stderr
        denied = _post(port, token)
        assert denied.status == 401
        denied.read()
        assert len(upstream.requests) == 1


# The runner's own environment for a lane's Claude Code, built the way `ClaudeCodeRunner` builds it for a run id, with stale
# logins set.
RUNNER_ENV = """import json, os
from runner.claude_code_runner import ClaudeCodeRunner
from runner.claude_token import TOKEN_ENV

os.environ.update({{"COX_PROXY_URL": {url!r}, "COX_PROXY_TOKEN": {token!r}, "ANTHROPIC_API_KEY": "fake-stale-key",
                    TOKEN_ENV: "fake-stale-oauth", "ANTHROPIC_BASE_URL": "http://stale.invalid"}})
env = ClaudeCodeRunner({{"tiers": {{"standard": "sonnet"}}}}, run_id={run_id!r})._agent_env(None)
print(json.dumps({{k: v for k, v in env.items() if k.startswith(("ANTHROPIC", "CLAUDE", "COX_PROXY"))}}))
"""
RUN_ID = "run-9:phase-a:t1"
RUN_HEADER = "x-cox-run: phase-a/run-9"


def runner_env(sandbox, port: int, token: str, run_id: str = RUN_ID) -> dict[str, str]:
    """The provider variables `ClaudeCodeRunner` with `run_id` gives its Claude Code child, pointed at the proxy on `port`."""
    return sandbox.python_json(RUNNER_ENV.format(url=f"http://127.0.0.1:{port}", token=token, run_id=run_id))


def test_a_lane_host_with_no_login_reaches_the_upstream_through_the_environment_the_runner_builds(sandbox, tmp_path):
    install, env, tokens = sandbox.install, listed_env(sandbox), tmp_path / "tokens.json"
    token = _enroll(sandbox, env, tokens)
    with _fake_upstream() as upstream, _serving(install, env, _accounts_file(tmp_path, 0o600), tokens, upstream.url) as port:
        upstream.release.set()
        child = runner_env(sandbox, port, token)
        assert child == {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}/claude", "ANTHROPIC_AUTH_TOKEN": token,
                         "ANTHROPIC_CUSTOM_HEADERS": RUN_HEADER}
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("POST", "/claude/v1/messages", BODY, {"Authorization": f"Bearer {child['ANTHROPIC_AUTH_TOKEN']}"})
        response = conn.getresponse()
        assert response.status == 200 and response.read() == b"".join(CHUNKS)
        assert upstream.requests[0]["headers"]["x-api-key"] == SECRET


def _raw(port: int, request: bytes) -> bytes:
    """Everything the proxy sends back for `request`, read until it closes the connection."""
    received = b""
    with socket.create_connection(("127.0.0.1", port), timeout=30) as conn:
        conn.sendall(request)
        while part := conn.recv(65536):
            received += part
    return received


def test_an_upstream_that_drops_mid_body_truncates_the_stream_and_a_chunked_request_is_a_411(sandbox, tmp_path):
    install, env, tokens = sandbox.install, listed_env(sandbox), tmp_path / "tokens.json"
    token = _enroll(sandbox, env, tokens)
    head = f"POST /claude/v1/truncate HTTP/1.1\r\nHost: proxy\r\nAuthorization: Bearer {token}\r\n".encode()
    with _fake_upstream() as upstream, _serving(install, env, _accounts_file(tmp_path, 0o600), tokens, upstream.url) as port:
        cut = _raw(port, head + b"Content-Length: 2\r\n\r\n{}")
        assert cut.startswith(b"HTTP/1.1 200"), cut
        assert CHUNKS[0] in cut and b"502" not in cut and b"upstream" not in cut, cut
        assert not cut.endswith(b"0\r\n\r\n"), cut  # a clean end would have the zero-length chunk
        refused = _raw(port, head + b"Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n")
        assert refused.startswith(b"HTTP/1.1 411"), refused
        assert len(upstream.requests) == 1


def test_an_oauth_account_reaches_the_upstream_as_a_bearer_with_the_oauth_beta(sandbox, tmp_path):
    install, env, tokens = sandbox.install, listed_env(sandbox), tmp_path / "tokens.json"
    token = _enroll(sandbox, env, tokens)
    accounts = _accounts_file(tmp_path, 0o600, oauth_first=True)
    with _fake_upstream() as upstream, _serving(install, env, accounts, tokens, upstream.url) as port:
        upstream.release.set()
        response = _post(port, token)
        assert response.status == 200
        assert response.read() == b"".join(CHUNKS)
        seen = upstream.requests[0]["headers"]
        assert seen["authorization"] == f"Bearer {OAUTH_SECRET}" and seen["anthropic-beta"] == "oauth-2025-04-20"
        assert "x-api-key" not in seen


def test_serve_refuses_an_accounts_file_open_to_group_or_other(install, tmp_path):
    (tmp_path / "home").mkdir()
    accounts = _accounts_file(tmp_path, 0o644)
    done = _cox(install, _env(install, tmp_path / "home"), "proxy", "serve", "--accounts", str(accounts),
                "--tokens", str(tmp_path / "tokens.json"), "--port", "0")
    assert done.returncode == 2 and str(accounts) in done.stderr and "0644" in done.stderr, done.stderr
