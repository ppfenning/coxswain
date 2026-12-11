"""`cox proxy serve` meters what it forwards: one `proxy_usage` row per request, in the sandbox store.

A fake upstream reports Claude usage; the proxy is the installed command, serving with `--upstream` at the fake. One
request carries `x-cox-run: <lane>/<run id>` and one does not. The rows hold the account, host, lane, run, token counts
and priced spend, and the spend summed over the window is the priced tokens.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request

from smoke.test_proxy_forward import READY_TIMEOUT_S, _enroll, _serving, listed_env, usage_upstream

# 1000 input and 500 output tokens at the sonnet rates, 3.00 and 15.00 USD per million.
PRICED = 0.0105
READ = """import json
from harness.store_dialect import connect
c = connect({url!r})
rows = c.query_all("SELECT account_id, host, lane, run_id, model, input_tokens, output_tokens, status, spend_usd "
                   "FROM proxy_usage ORDER BY lane")
print(json.dumps([list(r) for r in rows]))
"""


def _post(url: str, token: str, run: str | None) -> int:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    request = urllib.request.Request(f"{url}/claude/v1/messages", b'{"model": "claude-sonnet-4-5"}', headers)
    if run is not None:
        request.add_header("x-cox-run", run)
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()
        return response.status


def test_a_request_through_the_proxy_leaves_one_priced_row_per_account_lane_and_run(sandbox, tmp_path):
    env = listed_env(sandbox)
    accounts, tokens = tmp_path / "accounts.json", tmp_path / "tokens.json"
    account = {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-account-key-a"}
    accounts.write_text(json.dumps({"accounts": [account]}), encoding="utf-8")
    os.chmod(accounts, 0o600)
    token = _enroll(sandbox, env, tokens)

    with usage_upstream() as (upstream, _), _serving(sandbox.install, env, accounts, tokens, upstream, cwd=sandbox.home) as port:
        url = f"http://127.0.0.1:{port}"
        assert _post(url, token, "lane-1/run-9") == 200
        assert _post(url, token, None) == 200
        # The row is written after the stream ends, so the lane has its response a moment before the store has the row.
        deadline = time.monotonic() + READY_TIMEOUT_S
        rows = sandbox.python_json(READ.format(url=sandbox.store_url))
        while len(rows) < 2 and time.monotonic() < deadline:
            time.sleep(0.2)
            rows = sandbox.python_json(READ.format(url=sandbox.store_url))

    assert rows == [
        ["claude-a", "host-a", "lane-1", "run-9", "claude-sonnet-4-5", 1000, 500, 200, PRICED],
        ["claude-a", "host-a", "unknown", "unknown", "claude-sonnet-4-5", 1000, 500, 200, PRICED],
    ]
    assert round(sum(r[-1] for r in rows), 6) == round(2 * PRICED, 6)
