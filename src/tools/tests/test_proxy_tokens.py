import stat

from agent_tools.proxy_tokens import (
    TokenEntry,
    digest_of,
    is_enrolled,
    issue,
    load_tokens,
    new_token,
    parse_tokens,
    render_tokens,
    revoke,
    save_tokens,
    verify,
)

TOKEN_A = "fake-token-a"
TOKEN_B = "fake-token-b"
ENTRIES = issue(issue((), "host-a", TOKEN_A), "host-b", TOKEN_B)


def test_a_presented_token_names_its_host():
    assert verify(ENTRIES, TOKEN_A) == "host-a"
    assert verify(ENTRIES, TOKEN_B) == "host-b"


def test_an_unknown_token_and_an_empty_file_verify_to_none():
    assert verify(ENTRIES, "fake-token-c") is None
    assert verify((), TOKEN_A) is None


def test_revoke_removes_only_that_host():
    left = revoke(ENTRIES, "host-a")
    assert verify(left, TOKEN_A) is None and verify(left, TOKEN_B) == "host-b"
    assert not is_enrolled(left, "host-a") and is_enrolled(left, "host-b")


def test_enrolling_a_host_twice_keeps_only_the_newer_token():
    again = issue(ENTRIES, "host-a", "fake-token-a2")
    assert verify(again, TOKEN_A) is None and verify(again, "fake-token-a2") == "host-a"
    assert len(again) == 2


def test_the_rendered_file_holds_the_hash_and_not_the_token():
    text = render_tokens(ENTRIES)
    assert TOKEN_A not in text and digest_of(TOKEN_A) in text and "host-a" in text
    assert parse_tokens(text) == ENTRIES


def test_text_that_is_not_a_tokens_file_parses_to_none_and_empty_text_to_no_tokens():
    assert parse_tokens("") == ()
    assert parse_tokens("not json") is None
    assert parse_tokens('{"tokens": [{"host": "host-a"}]}') is None


def test_a_new_token_is_at_least_32_bytes_and_never_repeats():
    first, second = new_token(), new_token()
    assert len(bytes.fromhex(first)) >= 32 and first != second


def test_save_writes_mode_0600_and_load_reads_it_back(tmp_path):
    path = tmp_path / "tokens.json"
    assert load_tokens(path) == ()
    save_tokens(path, (TokenEntry(host="host-a", digest=digest_of(TOKEN_A)),))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert verify(load_tokens(path) or (), TOKEN_A) == "host-a"
