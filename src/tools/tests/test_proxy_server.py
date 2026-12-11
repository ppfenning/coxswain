import socket
import threading

from agent_tools.proxy_accounts import Account, AccountBook
from agent_tools.proxy_server import (
    Forward,
    ProxyServer,
    Refusal,
    bearer_of,
    frame_chunk,
    request_body_length,
    route_request,
    split_provider,
)
from agent_tools.proxy_tokens import issue, save_tokens

ACCOUNTS = (Account(id="claude-a", provider="claude", kind="api_key", secret="sk-fake-key-a"),)
ENTRIES = issue((), "host-a", "fake-token-a")
ROWS = [{"name": "host-a"}]
GOOD = {"Authorization": "Bearer fake-token-a", "content-type": "application/json"}


def test_the_first_path_segment_is_the_provider_and_is_stripped():
    assert split_provider("/claude/v1/messages?beta=true") == ("claude", "/v1/messages?beta=true")
    assert split_provider("/claude") == ("claude", "/")
    assert split_provider("/claude?x=1") == ("claude", "/?x=1")
    assert split_provider("/") == ("", "/")


def test_a_bearer_token_is_read_whatever_the_case():
    assert bearer_of({"authorization": "bearer abc"}) == "abc"
    assert bearer_of({"x-api-key": "abc"}) is None
    assert bearer_of({"Authorization": "Basic abc"}) is None


def test_an_enrolled_token_forwards_with_the_account_credential_and_not_the_host_token():
    decision = route_request("/claude/v1/messages", GOOD, ENTRIES, ACCOUNTS, None, ROWS)
    assert decision == Forward(
        url="https://api.anthropic.com/v1/messages",
        headers={"content-type": "application/json", "x-api-key": "sk-fake-key-a"},
        account_id=ACCOUNTS[0].id, host="host-a",
    )


def test_the_upstream_override_replaces_the_providers_base_url():
    decision = route_request("/claude/v1/messages", GOOD, ENTRIES, ACCOUNTS, "http://127.0.0.1:9/", ROWS)
    assert isinstance(decision, Forward) and decision.url == "http://127.0.0.1:9/v1/messages"


def test_an_unknown_revoked_or_absent_token_is_a_401():
    for headers in ({"Authorization": "Bearer other"}, {}):
        assert route_request("/claude/v1/messages", headers, ENTRIES, ACCOUNTS, None, ROWS) == Refusal(401, "unknown or revoked host token")
    assert isinstance(route_request("/claude/v1/messages", GOOD, (), ACCOUNTS, None, ROWS), Refusal)


def test_a_host_the_store_does_not_list_is_a_403():
    refused = Refusal(403, "host host-a is not a listed lane host")
    assert route_request("/claude/v1/messages", GOOD, ENTRIES, ACCOUNTS, None, []) == refused
    assert route_request("/claude/v1/messages", GOOD, ENTRIES, ACCOUNTS, None, [{"name": "host-b"}]) == refused


def test_a_provider_with_no_account_is_a_404():
    decision = route_request("/gemini/v1/x", GOOD, ENTRIES, ACCOUNTS, None, ROWS)
    assert isinstance(decision, Refusal) and decision.status == 404


def test_a_body_length_is_its_content_length_and_zero_when_absent():
    assert request_body_length({"content-LENGTH": "34"}) == 34
    assert request_body_length({}) == 0


def test_a_chunked_request_is_a_411_whatever_the_case():
    decision = request_body_length({"Transfer-Encoding": "Chunked"})
    assert isinstance(decision, Refusal) and decision.status == 411


def test_a_non_numeric_or_negative_content_length_is_a_400():
    for raw in ("abc", "-1", ""):
        decision = request_body_length({"Content-Length": raw})
        assert isinstance(decision, Refusal) and decision.status == 400, raw


def test_a_chunk_is_framed_with_its_hex_length():
    assert frame_chunk(b"event: a\n\n") == b"a\r\nevent: a\n\n\r\n"


def test_a_refused_request_is_answered_without_reading_its_declared_body(tmp_path):
    tokens = tmp_path / "tokens.json"
    save_tokens(tokens, ENTRIES)
    server = ProxyServer(("127.0.0.1", 0), AccountBook(tmp_path / "accounts.json", ACCOUNTS), tokens, None, lambda: ROWS)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        head = b"POST /claude/v1/messages HTTP/1.1\r\nHost: proxy\r\nAuthorization: Bearer other\r\nContent-Length: 1048576\r\n\r\n"
        with socket.create_connection(server.server_address, timeout=5) as conn:
            conn.sendall(head + b"{}")  # a few bytes of the megabyte it declares: a handler that reads the body first waits here
            reply = conn.recv(65536)
    finally:
        server.shutdown()
        server.server_close()
    assert reply.startswith(b"HTTP/1.1 401"), reply
