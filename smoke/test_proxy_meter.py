"""`cox proxy serve` meters what it forwards: one `proxy_usage` row per request, in the sandbox store.

A fake upstream reports Claude usage; the proxy is the installed command, serving with `--upstream` at the fake. One
request carries `x-cox-run: <lane>/<run id>` and one does not. The rows hold the account, host, lane, run, token counts
and priced spend, and the spend summed over the window is the priced tokens.
"""

from __future__ import annotations

import time

from smoke.test_proxy_forward import (
    CLAUDE_HEADERS,
    MODEL_BODY,
    READY_TIMEOUT_S,
    _enroll,
    _post,
    _serving,
    listed_env,
    usage_upstream,
    write_accounts,
)

# 1000 input and 500 output tokens at the sonnet rates, 3.00 and 15.00 USD per million.
PRICED = 0.0105
READ = """import json
from harness.store_dialect import connect
c = connect({url!r})
rows = c.query_all("SELECT account_id, host, lane, run_id, model, input_tokens, output_tokens, status, spend_usd "
                   "FROM proxy_usage ORDER BY lane")
print(json.dumps([list(r) for r in rows]))
"""


# The custom headers the runner builds for a lane's Claude Code, with a proxy named and a `run:phase` run id.
RUNNER_HEADERS = """import json, os
from runner.claude_code_runner import ClaudeCodeRunner

os.environ.update({{"COX_PROXY_URL": {url!r}, "COX_PROXY_TOKEN": {token!r}}})
runner = ClaudeCodeRunner({{"tiers": {{"standard": "sonnet"}}}}, run_id="run-9:lane-1")
print(json.dumps(runner._agent_env(None)["ANTHROPIC_CUSTOM_HEADERS"]))
"""


def _rows(sandbox, count: int) -> list[list]:
    """The `proxy_usage` rows once there are `count`. The row is written after the stream ends, so the lane has its
    response a moment before the store has the row."""
    deadline = time.monotonic() + READY_TIMEOUT_S
    rows = sandbox.python_json(READ.format(url=sandbox.store_url))
    while len(rows) < count and time.monotonic() < deadline:
        time.sleep(0.2)
        rows = sandbox.python_json(READ.format(url=sandbox.store_url))
    return rows


def _status(port: int, token: str, run: str | None) -> int:
    """The status of a Claude request, tagged `x-cox-run: <run>` when `run` is given, with its body read to the end."""
    tag = {} if run is None else {"x-cox-run": run}
    response = _post(port, token, body=MODEL_BODY, headers={**CLAUDE_HEADERS, **tag})
    response.read()
    return response.status


def test_a_request_through_the_proxy_leaves_one_priced_row_per_account_lane_and_run(sandbox, tmp_path):
    env = listed_env(sandbox)
    tokens = tmp_path / "tokens.json"
    accounts = write_accounts(tmp_path, [{"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-account-key-a"}])
    token = _enroll(sandbox, env, tokens)

    with usage_upstream() as (upstream, _), _serving(sandbox.install, env, accounts, tokens, upstream, cwd=sandbox.home) as port:
        assert _status(port, token, "lane-1/run-9") == 200
        assert _status(port, token, None) == 200
        rows = _rows(sandbox, 2)

    assert rows == [
        ["claude-a", "host-a", "lane-1", "run-9", "claude-sonnet-4-5", 1000, 500, 200, PRICED],
        ["claude-a", "host-a", "unknown", "unknown", "claude-sonnet-4-5", 1000, 500, 200, PRICED],
    ]
    assert round(sum(r[-1] for r in rows), 6) == round(2 * PRICED, 6)


def test_the_header_the_runner_builds_for_a_lane_meters_that_lane_and_run(sandbox, tmp_path):
    env = listed_env(sandbox)
    tokens = tmp_path / "tokens.json"
    accounts = write_accounts(tmp_path, [{"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-account-key-a"}])
    token = _enroll(sandbox, env, tokens)

    with usage_upstream() as (upstream, _), _serving(sandbox.install, env, accounts, tokens, upstream, cwd=sandbox.home) as port:
        built = sandbox.python_json(RUNNER_HEADERS.format(url=f"http://127.0.0.1:{port}", token=token))
        sent = dict(line.split(": ", 1) for line in built.split("\n"))  # one `Name: value` header per line, as the CLI is told
        response = _post(port, token, body=MODEL_BODY, headers={**CLAUDE_HEADERS, **sent})
        response.read()
        assert response.status == 200
        rows = _rows(sandbox, 1)

    assert [r[:4] for r in rows] == [["claude-a", "host-a", "lane-1", "run-9"]]
