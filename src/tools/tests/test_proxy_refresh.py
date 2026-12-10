import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_tools.proxy_accounts import (
    Account,
    AccountBook,
    credential_for_request,
    find_entry,
    parse_accounts,
    replace_entry,
    write_accounts_atomic,
)
from agent_tools.proxy_refresh import encode_body, merge_refresh, refresh_body, refresh_due, token_url

ENTRY = {"id": "claude-b", "provider": "claude", "kind": "oauth", "access_token": "fake-old-access", "refresh_token": "fake-old-refresh", "expires_at": 1000.0}


def test_refresh_is_due_when_under_120_seconds_remain():
    assert refresh_due(1119.0, 1000.0) and refresh_due(1000.0, 1000.0) and refresh_due(900.0, 1000.0)
    assert not refresh_due(1120.0, 1000.0) and not refresh_due(1121.0, 1000.0)
    assert not refresh_due(None, 1000.0)


def test_the_body_is_a_refresh_grant_and_names_a_client_only_when_given():
    assert refresh_body("fake-r", None) == {"grant_type": "refresh_token", "refresh_token": "fake-r"}
    assert refresh_body("fake-r", "fake-client")["client_id"] == "fake-client"
    assert encode_body("claude", {"a": "b"}) == (b'{"a": "b"}', "application/json")
    assert encode_body("gemini", {"a": "b c"}) == (b"a=b+c", "application/x-www-form-urlencoded")


def test_the_entry_then_the_flag_then_the_default_names_the_endpoint():
    assert token_url("http://entry", "http://flag", "claude") == "http://entry"
    assert token_url(None, "http://flag", "claude") == "http://flag"
    assert (token_url(None, None, "claude") or "").startswith("https://")
    assert token_url(None, None, "unknown") is None


def test_a_response_replaces_the_tokens_and_keeps_the_old_refresh_token_when_it_sends_none():
    kept = merge_refresh(ENTRY, {"access_token": "fake-new-access", "expires_in": 3600}, 2000.0)
    assert kept == {**ENTRY, "access_token": "fake-new-access", "expires_at": 5600.0}
    rotated = merge_refresh(ENTRY, {"access_token": "fake-new-access", "refresh_token": "fake-new-refresh", "expires_in": 60}, 2000.0)
    assert isinstance(rotated, dict) and rotated["refresh_token"] == "fake-new-refresh" and rotated["expires_at"] == 2060.0
    assert ENTRY["access_token"] == "fake-old-access"


def test_a_response_without_an_access_token_is_a_reason():
    assert "no access_token" in str(merge_refresh(ENTRY, {"error": "invalid_grant"}, 2000.0))


def test_replace_entry_swaps_one_entry_and_leaves_the_document_alone():
    document = {"accounts": [{"id": "a", "kind": "api_key"}, {"id": "claude-b", "x": 1}], "note": "kept"}
    swapped = replace_entry(document, {"id": "claude-b", "x": 2})
    assert swapped == {"accounts": [{"id": "a", "kind": "api_key"}, {"id": "claude-b", "x": 2}], "note": "kept"}
    assert document["accounts"][1] == {"id": "claude-b", "x": 1}
    assert find_entry(document, "claude-b") == {"id": "claude-b", "x": 1} and find_entry(document, "none") is None


def test_the_accounts_file_is_replaced_whole_at_mode_0600_with_no_temp_left(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text("{}", encoding="utf-8")
    os.chmod(path, 0o640)
    write_accounts_atomic(path, {"accounts": [ENTRY]})
    assert json.loads(path.read_text(encoding="utf-8")) == {"accounts": [ENTRY]}
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert [p.name for p in tmp_path.iterdir()] == ["accounts.json"]


class _TokenEndpoint:
    """A loopback token endpoint that counts its posts and answers `status` with `payload`."""

    def __init__(self, status: int, payload: dict) -> None:
        self.posts: list[bytes] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                owner.posts.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _book(tmp_path) -> tuple[AccountBook, Account]:
    path = tmp_path / "accounts.json"
    write_accounts_atomic(path, {"accounts": [ENTRY]})
    accounts, _ = parse_accounts(path.read_text(encoding="utf-8"))
    return AccountBook(path, accounts), accounts[0]


def test_concurrent_requests_for_a_due_account_post_once_and_the_file_holds_the_new_tokens(tmp_path):
    endpoint = _TokenEndpoint(200, {"access_token": "fake-new-access", "expires_in": 3600})
    try:
        book, account = _book(tmp_path)
        results: list[Account | str] = []
        threads = [
            threading.Thread(target=lambda: results.append(credential_for_request(book, account, endpoint.url, 1000.0)))
            for _ in range(4)
        ]
        [t.start() for t in threads]
        [t.join(timeout=30) for t in threads]
    finally:
        endpoint.close()
    assert len(endpoint.posts) == 1
    assert [r.secret if isinstance(r, Account) else r for r in results] == ["fake-new-access"] * 4
    saved = json.loads(book.path.read_text(encoding="utf-8"))["accounts"][0]
    assert saved["access_token"] == "fake-new-access" and saved["refresh_token"] == "fake-old-refresh"
    assert oct(book.path.stat().st_mode & 0o777) == "0o600"


def test_a_failed_refresh_marks_the_login_invalid_and_posts_no_second_time(tmp_path):
    endpoint = _TokenEndpoint(400, {"error": "invalid_grant"})
    try:
        book, account = _book(tmp_path)
        first = credential_for_request(book, account, endpoint.url, 1000.0)
        second = credential_for_request(book, account, endpoint.url, 1000.0)
    finally:
        endpoint.close()
    assert isinstance(first, str) and "HTTP 400" in first and "claude-b" in first
    assert second == first and len(endpoint.posts) == 1
    assert json.loads(book.path.read_text(encoding="utf-8"))["accounts"][0]["access_token"] == "fake-old-access"


def test_a_transient_failure_returns_its_reason_without_marking_the_login_and_posts_again(tmp_path):
    endpoint = _TokenEndpoint(503, {"error": "temporarily_unavailable"})
    try:
        book, account = _book(tmp_path)
        first = credential_for_request(book, account, endpoint.url, 1000.0)
        second = credential_for_request(book, account, endpoint.url, 1000.0)
    finally:
        endpoint.close()
    assert isinstance(first, str) and "HTTP 503" in first and "claude-b" in first
    assert isinstance(second, str) and "HTTP 503" in second
    assert len(endpoint.posts) == 2
    assert book.invalid_reason(account.id) is None


def test_a_429_from_the_token_endpoint_is_transient_and_posts_again(tmp_path):
    endpoint = _TokenEndpoint(429, {"error": "rate_limited"})
    try:
        book, account = _book(tmp_path)
        first = credential_for_request(book, account, endpoint.url, 1000.0)
        second = credential_for_request(book, account, endpoint.url, 1000.0)
    finally:
        endpoint.close()
    assert isinstance(first, str) and "HTTP 429" in first
    assert isinstance(second, str) and "HTTP 429" in second
    assert len(endpoint.posts) == 2
    assert book.invalid_reason(account.id) is None


def test_a_login_the_file_cannot_take_is_kept_in_the_book_and_written_on_the_next_request(tmp_path, capsys):
    if os.geteuid() == 0:
        pytest.skip("root writes into a read-only directory")
    endpoint = _TokenEndpoint(200, {"access_token": "fake-new-access", "refresh_token": "fake-new-refresh", "expires_in": 3600})
    try:
        book, account = _book(tmp_path)
        os.chmod(tmp_path, 0o500)
        try:
            first = credential_for_request(book, account, endpoint.url, 1000.0)
        finally:
            os.chmod(tmp_path, 0o700)
        assert isinstance(first, Account) and first.secret == "fake-new-access"
        reported = capsys.readouterr().err
        assert "cannot save the refreshed login" in reported
        assert "fake-new-access" not in reported and "fake-new-refresh" not in reported
        assert book.invalid_reason(account.id) is None
        assert book.current(account.id).secret == "fake-new-access"
        assert json.loads(book.path.read_text(encoding="utf-8"))["accounts"][0]["refresh_token"] == "fake-old-refresh"
        second = credential_for_request(book, account, endpoint.url, 1000.0)
    finally:
        endpoint.close()
    assert isinstance(second, Account) and second.secret == "fake-new-access"
    assert len(endpoint.posts) == 1
    saved = json.loads(book.path.read_text(encoding="utf-8"))["accounts"][0]
    assert saved["access_token"] == "fake-new-access" and saved["refresh_token"] == "fake-new-refresh"
    assert book.unsaved(account.id) is None


def test_a_retry_that_still_cannot_save_the_login_reports_it_again(tmp_path, capsys):
    if os.geteuid() == 0:
        pytest.skip("root writes into a read-only directory")
    endpoint = _TokenEndpoint(200, {"access_token": "fake-new-access", "refresh_token": "fake-new-refresh", "expires_in": 3600})
    try:
        book, account = _book(tmp_path)
        os.chmod(tmp_path, 0o500)
        try:
            credential_for_request(book, account, endpoint.url, 1000.0)
            capsys.readouterr()
            second = credential_for_request(book, account, endpoint.url, 1000.0)
        finally:
            os.chmod(tmp_path, 0o700)
    finally:
        endpoint.close()
    assert isinstance(second, Account) and second.secret == "fake-new-access"
    reported = capsys.readouterr().err
    assert "cannot save the refreshed login" in reported
    assert "fake-new-access" not in reported and "fake-new-refresh" not in reported
    assert book.unsaved(account.id) is not None
