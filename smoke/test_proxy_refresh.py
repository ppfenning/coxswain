"""`cox proxy serve` refreshes an oauth login on the proxy host, run as the installed command.

An account about to expire first posts to a fake token endpoint, then the request reaches a fake upstream with the new
access token, and the accounts file holds the new tokens at mode 0600. A refused refresh is a 503 with its reason and
nothing reaches the upstream.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from smoke.test_proxy_forward import READY_TIMEOUT_S, _enroll, _fake_upstream, _post, listed_env

OLD_ACCESS, NEW_ACCESS = "fake-old-access", "fake-new-access"
OLD_REFRESH, NEW_REFRESH = "fake-old-refresh", "fake-new-refresh"


@contextmanager
def _token_endpoint(status: int, payload: dict):
    """A loopback token endpoint answering every post with `status` and `payload`; yields the bodies it was posted."""
    posts: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            posts.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", posts
    finally:
        server.shutdown()
        server.server_close()


def _expiring_accounts(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.json"
    entry = {
        "id": "claude-b", "provider": "claude", "kind": "oauth", "access_token": OLD_ACCESS,
        "refresh_token": OLD_REFRESH, "expires_at": time.time() + 30,
    }
    path.write_text(json.dumps({"accounts": [entry]}), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


@contextmanager
def _serving(install, env, accounts: Path, tokens: Path, upstream_url: str, token_url: str):
    proc = subprocess.Popen(
        [str(install.cox), "proxy", "serve", "--accounts", str(accounts), "--tokens", str(tokens), "--port", "0",
         "--upstream", upstream_url, "--token-url", token_url],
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


def test_an_expiring_login_is_refreshed_before_the_request_goes_upstream(sandbox, tmp_path):
    env, tokens, accounts = listed_env(sandbox), tmp_path / "tokens.json", _expiring_accounts(tmp_path)
    token = _enroll(sandbox, env, tokens)
    answer = {"access_token": NEW_ACCESS, "refresh_token": NEW_REFRESH, "expires_in": 3600}
    with _token_endpoint(200, answer) as (token_url, posts), _fake_upstream() as upstream:
        upstream.release.set()
        with _serving(sandbox.install, env, accounts, tokens, upstream.url, token_url) as port:
            response = _post(port, token)
            assert response.status == 200
            response.read()
        assert len(posts) == 1 and OLD_REFRESH in posts[0].decode()
        assert upstream.requests[0]["headers"]["authorization"] == f"Bearer {NEW_ACCESS}"
    saved = json.loads(accounts.read_text(encoding="utf-8"))["accounts"][0]
    assert (saved["access_token"], saved["refresh_token"]) == (NEW_ACCESS, NEW_REFRESH)
    assert saved["expires_at"] > time.time() + 3000
    assert oct(accounts.stat().st_mode & 0o777) == "0o600"


def test_a_refused_refresh_is_a_503_with_its_reason_and_nothing_reaches_the_upstream(sandbox, tmp_path):
    env, tokens, accounts = listed_env(sandbox), tmp_path / "tokens.json", _expiring_accounts(tmp_path)
    token = _enroll(sandbox, env, tokens)
    with _token_endpoint(400, {"error": "invalid_grant"}) as (token_url, posts), _fake_upstream() as upstream:
        with _serving(sandbox.install, env, accounts, tokens, upstream.url, token_url) as port:
            for _ in range(2):
                response = _post(port, token)
                body = response.read().decode()
                assert response.status == 503 and "HTTP 400" in body and "claude-b" in body
        assert len(posts) == 1 and upstream.requests == []
    assert json.loads(accounts.read_text(encoding="utf-8"))["accounts"][0]["access_token"] == OLD_ACCESS
