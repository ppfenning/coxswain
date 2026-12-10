import json

from agent_tools import proxy_meter
from agent_tools.proxy_meter import Usage

CLAUDE_JSON = json.dumps({"model": "claude-sonnet-4-5", "usage": {"input_tokens": 100, "output_tokens": 40}}).encode()
CLAUDE_SSE = (
    b'event: message_start\ndata: {"type":"message_start","message":{"model":"claude-opus-4-1",'
    b'"usage":{"input_tokens":200,"cache_read_input_tokens":50,"output_tokens":1}}}\n\n'
    b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":7}}\n\n'
    b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":30}}\n\n'
)
GEMINI_JSON = json.dumps({"modelVersion": "gemini-2.5-pro", "usageMetadata": {
    "promptTokenCount": 10, "candidatesTokenCount": 4, "thoughtsTokenCount": 6}}).encode()
GEMINI_SSE = (
    b'data: {"response":{"usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":1}}}\r\n\r\n'
    b'data: {"response":{"modelVersion":"gemini-2.5-flash","usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":9}}}\r\n\r\n'
)


def test_a_claude_json_body_reports_its_usage():
    assert proxy_meter.usage_from_body(CLAUDE_JSON) == Usage("claude-sonnet-4-5", 100, 40)


def test_a_claude_stream_takes_input_from_the_start_and_output_from_the_last_event():
    assert proxy_meter.usage_from_body(CLAUDE_SSE) == Usage("claude-opus-4-1", 250, 30)


def test_a_gemini_json_body_and_a_gemini_stream_report_their_usage():
    assert proxy_meter.usage_from_body(GEMINI_JSON) == Usage("gemini-2.5-pro", 10, 10)
    assert proxy_meter.usage_from_body(GEMINI_SSE) == Usage("gemini-2.5-flash", 10, 9)
    assert proxy_meter.usage_from_body(b'[{"usageMetadata":{"promptTokenCount":3,"candidatesTokenCount":2}}]') == Usage("", 3, 2)


def test_a_body_without_usage_or_that_is_not_json_reports_none():
    assert proxy_meter.usage_from_body(b'{"models": []}') is None
    assert proxy_meter.usage_from_body(b"not json") is None
    assert proxy_meter.usage_from_body(b"\x1f\x8bbroken", "gzip") is None


def test_a_gzip_body_is_read_after_it_is_unpacked():
    import gzip

    assert proxy_meter.usage_from_body(gzip.compress(CLAUDE_JSON), "gzip") == Usage("claude-sonnet-4-5", 100, 40)


def test_tokens_are_priced_by_model_family_and_an_unknown_model_at_the_highest_rate():
    assert proxy_meter.price_tokens("claude-sonnet-4-5", 1_000_000, 1_000_000) == 18.0
    assert proxy_meter.price_tokens("gemini-2.5-flash-lite", 1_000_000, 1_000_000) == 0.5
    assert proxy_meter.price_tokens("gemini-2.5-flash", 1_000_000, 0) == 0.3
    assert proxy_meter.price_tokens("mystery-1", 1_000_000, 1_000_000) == 90.0
    assert proxy_meter.price_tokens("claude-opus-4-1", 0, 0) == 0.0


def test_the_run_header_splits_at_the_first_slash_and_anything_else_is_unknown():
    assert proxy_meter.lane_and_run("lane-1/run-9") == ("lane-1", "run-9")
    assert proxy_meter.lane_and_run("lane-1/a/b") == ("lane-1", "a/b")
    for bad in (None, "", "lane-1", "/run", "lane/"):
        assert proxy_meter.lane_and_run(bad) == ("unknown", "unknown")
    assert proxy_meter.header_value({"X-Cox-Run": "l/r"}, proxy_meter.RUN_HEADER) == "l/r"


def test_the_request_names_a_model_by_its_body_or_its_gemini_path():
    assert proxy_meter.request_model("/v1/messages", b'{"model": "claude-haiku-4-5"}') == "claude-haiku-4-5"
    assert proxy_meter.request_model("/v1beta/models/gemini-2.5-pro:streamGenerateContent?alt=sse", None) == "gemini-2.5-pro"
    assert proxy_meter.request_model("/v1/models", None) == "unknown"


def test_a_row_carries_the_account_host_lane_run_tokens_and_priced_spend():
    row = proxy_meter.build_row("k1", "claude-a", "host-a", "lane-1/run-9", "req-model", Usage("", 1_000_000, 0), 200, "2026-12-10T00:00:00Z")
    assert row == {
        "key": "k1", "account_id": "claude-a", "host": "host-a", "lane": "lane-1", "run_id": "run-9",
        "model": "req-model", "input_tokens": 1_000_000, "output_tokens": 0, "status": 200, "spend_usd": 15.0,
        "used_at": "2026-12-10T00:00:00Z",
    }
    bare = proxy_meter.build_row("k2", "claude-a", "host-a", None, "m", None, 502, "2026-12-10T00:00:01Z")
    assert (bare["lane"], bare["run_id"], bare["input_tokens"], bare["spend_usd"]) == ("unknown", "unknown", 0, 0.0)


def test_spend_sums_one_account_over_a_half_open_window():
    rows = [
        {"account_id": "a", "spend_usd": 1.5, "used_at": "2026-12-10T00:00:00Z"},
        {"account_id": "a", "spend_usd": 2.25, "used_at": "2026-12-10T00:59:59Z"},
        {"account_id": "a", "spend_usd": 4.0, "used_at": "2026-12-10T01:00:00Z"},
        {"account_id": "b", "spend_usd": 8.0, "used_at": "2026-12-10T00:30:00Z"},
    ]
    assert proxy_meter._sum_spend(rows, "a", "2026-12-10T00:00:00Z", "2026-12-10T01:00:00Z") == 3.75


def test_the_tee_keeps_a_small_body_whole_and_a_large_one_by_its_two_ends():
    tee = proxy_meter.BodyTee()
    tee.add(b"abc")
    tee.add(b"def")
    assert tee.body() == b"abcdef"
    big = proxy_meter.BodyTee()
    size = 4 * 1024 * 1024
    for chunk in (b"H" * size, b"M" * size, b"T" * size):
        big.add(chunk)
    assert big.body() == b"H" * size + b"T" * size
