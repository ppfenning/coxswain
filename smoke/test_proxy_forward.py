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
import subprocess
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHUNKS = [b"event: message_start\ndata: {}\n\n", b"event: content\ndata: {\"text\": \"hi\"}\n\n", b"event: stop\ndata: {}\n\n"]
SECRET = "sk-fake-account-key-a"
READY_TIMEOUT_S = 60
BODY = b'{"model": "fake", "stream": true}'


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


def _env(install, home: Path) -> dict[str, str]:
    """The sandboxed environment with a home of its own and no provider login of any kind."""
    env = {k: v for k, v in install.env.items() if not k.startswith(("ANTHROPIC", "CLAUDE"))}
    return {**env, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}


def _cox(install, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(install.cox), *args], env=env, capture_output=True, text=True, timeout=60, check=False)


def _accounts_file(tmp_path: Path, mode: int) -> Path:
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": [
        {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": SECRET},
        {"id": "claude-b", "provider": "claude", "kind": "oauth", "access_token": "fake-oauth-token-b"},
    ]}), encoding="utf-8")
    os.chmod(path, mode)
    return path


@contextmanager
def _serving(install, env, accounts: Path, tokens: Path, upstream_url: str):
    """`cox proxy serve` on a free loopback port; yields that port once the command says it is listening."""
    proc = subprocess.Popen(
        [str(install.cox), "proxy", "serve", "--accounts", str(accounts), "--tokens", str(tokens), "--port", "0",
         "--upstream", upstream_url],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        ready, _, _ = select.select([proc.stdout], [], [], READY_TIMEOUT_S)
        line = proc.stdout.readline() if ready else ""
        assert line.startswith("proxy: listening on http://127.0.0.1:"), f"no listening line: {line!r} {proc.poll()}"
        yield int(line.rsplit(":", 1)[1])
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _post(port: int, token: str) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("POST", "/claude/v1/messages", BODY, {
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "anthropic-version": "2023-06-01",
    })
    return conn.getresponse()


def test_a_enrolled_host_reaches_the_upstream_with_the_account_credential_and_a_revoked_one_does_not(install, tmp_path):
    env, tokens = _env(install, tmp_path / "home"), tmp_path / "tokens.json"
    (tmp_path / "home").mkdir()
    enrolled = _cox(install, env, "proxy", "enroll", "host-a", "--tokens", str(tokens))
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


def test_serve_refuses_an_accounts_file_open_to_group_or_other(install, tmp_path):
    (tmp_path / "home").mkdir()
    accounts = _accounts_file(tmp_path, 0o644)
    done = _cox(install, _env(install, tmp_path / "home"), "proxy", "serve", "--accounts", str(accounts),
                "--tokens", str(tmp_path / "tokens.json"), "--port", "0")
    assert done.returncode == 2 and str(accounts) in done.stderr and "0644" in done.stderr, done.stderr
