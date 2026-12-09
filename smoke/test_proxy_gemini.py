"""`cox proxy serve` with a Gemini account, run as the installed command against a fake upstream on a loopback port.

A request under `/gemini/` carrying an enrolled host's token reaches the upstream with the account's credential and not the
host token or the lane's own key, and the upstream's streamed body arrives unchanged.
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path

from smoke.test_proxy_forward import CHUNKS, _enroll, _fake_upstream, _serving, listed_env

SECRET = "fake-gemini-key-a"
OAUTH_SECRET = "fake-gemini-oauth-b"
BODY = b'{"contents": [], "stream": true}'
PATH = "/gemini/v1beta/models/fake:streamGenerateContent"


def _accounts_file(tmp_path: Path, account: dict) -> Path:
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": [account]}), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _post(port: int, token: str) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("POST", PATH, BODY, {
        "Authorization": f"Bearer {token}", "x-goog-api-key": "fake-lane-key", "Content-Type": "application/json",
    })
    return conn.getresponse()


def _through_the_proxy(sandbox, tmp_path: Path, account: dict) -> tuple[dict, bytes, str]:
    install, env, tokens = sandbox.install, listed_env(sandbox), tmp_path / "tokens.json"
    token = _enroll(sandbox, env, tokens)
    with _fake_upstream() as upstream, _serving(install, env, _accounts_file(tmp_path, account), tokens, upstream.url) as port:
        upstream.release.set()
        response = _post(port, token)
        assert response.status == 200
        body = response.read()
        return upstream.requests[0], body, token


def test_an_oauth_account_reaches_the_upstream_as_a_bearer_and_the_body_streams_back_unchanged(sandbox, tmp_path):
    account = {"id": "gemini-b", "provider": "gemini", "kind": "oauth", "access_token": OAUTH_SECRET}
    seen, body, token = _through_the_proxy(sandbox, tmp_path, account)
    assert body == b"".join(CHUNKS)
    assert seen["path"] == PATH.removeprefix("/gemini") and seen["body"] == BODY
    assert seen["headers"]["authorization"] == f"Bearer {OAUTH_SECRET}"
    assert "x-goog-api-key" not in seen["headers"] and token not in json.dumps(seen["headers"])


def test_an_api_key_account_reaches_the_upstream_in_the_api_key_header_and_the_body_streams_back_unchanged(sandbox, tmp_path):
    account = {"id": "gemini-a", "provider": "gemini", "kind": "api_key", "api_key": SECRET}
    seen, body, token = _through_the_proxy(sandbox, tmp_path, account)
    assert body == b"".join(CHUNKS)
    assert seen["headers"]["x-goog-api-key"] == SECRET
    assert "authorization" not in seen["headers"] and token not in json.dumps(seen["headers"])
    assert "fake-lane-key" not in json.dumps(seen["headers"])
