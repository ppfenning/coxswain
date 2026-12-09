"""`cox proxy serve` with a Gemini account, run as the installed command against a fake upstream on a loopback port.

A request under `/gemini/` carrying an enrolled host's token reaches the upstream with the account's credential and not the
host token or the lane's own key, and the upstream's streamed body arrives unchanged. The path picks the account: a
`/v1internal` path needs an oauth account and any other path an api_key account, and a mismatch is a 400 that never
reaches the upstream.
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
API_PATH = "/gemini/v1beta/models/fake:streamGenerateContent"
CODE_ASSIST_PATH = "/gemini/v1internal:streamGenerateContent"
API_ACCOUNT = {"id": "gemini-a", "provider": "gemini", "kind": "api_key", "api_key": SECRET}
OAUTH_ACCOUNT = {"id": "gemini-b", "provider": "gemini", "kind": "oauth", "access_token": OAUTH_SECRET}


def _accounts_file(tmp_path: Path, accounts: list[dict]) -> Path:
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": accounts}), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _post(port: int, token: str, path: str) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("POST", path, BODY, {
        "Authorization": f"Bearer {token}", "x-goog-api-key": "fake-lane-key", "Content-Type": "application/json",
    })
    return conn.getresponse()


def _through_the_proxy(sandbox, tmp_path: Path, accounts: list[dict], path: str) -> tuple[int, dict | None, bytes, str]:
    install, env, tokens = sandbox.install, listed_env(sandbox), tmp_path / "tokens.json"
    token = _enroll(sandbox, env, tokens)
    with _fake_upstream() as upstream, _serving(install, env, _accounts_file(tmp_path, accounts), tokens, upstream.url) as port:
        upstream.release.set()
        response = _post(port, token, path)
        body = response.read()
        return response.status, (upstream.requests[0] if upstream.requests else None), body, token


def test_an_oauth_account_reaches_the_upstream_as_a_bearer_and_the_body_streams_back_unchanged(sandbox, tmp_path):
    status, seen, body, token = _through_the_proxy(sandbox, tmp_path, [OAUTH_ACCOUNT], CODE_ASSIST_PATH)
    assert status == 200 and body == b"".join(CHUNKS)
    assert seen["path"] == CODE_ASSIST_PATH.removeprefix("/gemini") and seen["body"] == BODY
    assert seen["headers"]["authorization"] == f"Bearer {OAUTH_SECRET}"
    assert "x-goog-api-key" not in seen["headers"] and token not in json.dumps(seen["headers"])


def test_an_api_key_account_reaches_the_upstream_in_the_api_key_header_and_the_body_streams_back_unchanged(sandbox, tmp_path):
    status, seen, body, token = _through_the_proxy(sandbox, tmp_path, [API_ACCOUNT], API_PATH)
    assert status == 200 and body == b"".join(CHUNKS)
    assert seen["headers"]["x-goog-api-key"] == SECRET
    assert "authorization" not in seen["headers"] and token not in json.dumps(seen["headers"])
    assert "fake-lane-key" not in json.dumps(seen["headers"])


def test_two_accounts_of_mixed_kinds_are_picked_by_the_request_path(sandbox, tmp_path):
    accounts = [API_ACCOUNT, OAUTH_ACCOUNT]
    _, code_assist, _, _ = _through_the_proxy(sandbox, tmp_path, accounts, CODE_ASSIST_PATH)
    assert code_assist["headers"]["authorization"] == f"Bearer {OAUTH_SECRET}"
    _, api, _, _ = _through_the_proxy(sandbox, tmp_path, accounts, API_PATH)
    assert api["headers"]["x-goog-api-key"] == SECRET and "authorization" not in api["headers"]


def test_a_code_assist_path_with_only_an_api_key_account_is_a_400_that_never_reaches_the_upstream(sandbox, tmp_path):
    status, seen, body, _ = _through_the_proxy(sandbox, tmp_path, [API_ACCOUNT], CODE_ASSIST_PATH)
    assert status == 400 and seen is None and b"oauth" in body


def test_an_api_path_with_only_an_oauth_account_is_a_400_that_never_reaches_the_upstream(sandbox, tmp_path):
    status, seen, body, _ = _through_the_proxy(sandbox, tmp_path, [OAUTH_ACCOUNT], API_PATH)
    assert status == 400 and seen is None and b"api_key" in body
