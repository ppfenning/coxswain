"""`cox proxy serve` sends a request to the account with headroom and refuses one when every account is at its stop.

Two accounts carry a spend ceiling and a window; `proxy_usage` rows are seeded for them in the sandbox store. The proxy is
the installed command, serving with `--upstream` at a fake that counts the requests it receives. The first request goes to
the account with more headroom. Once both accounts are seeded to their stop, the next gets a 429, the fake sees no
second request, and no row is metered for it. That the real Claude CLI surfaces the 429 body, `{"error": "<string>"}`,
as the run's reason, and how it retries a 429, are not exercised here; a unit test shows only that the cause rule
classifies the reason string as a limit stop.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

from smoke.test_proxy_forward import (
    MODEL_BODY,
    READY_TIMEOUT_S,
    _enroll,
    _post,
    _serving,
    listed_env,
    usage_upstream,
    write_accounts,
)

LARGE_BODY = MODEL_BODY[:-1] + b', "pad": "' + b"x" * (2 * 1024 * 1024) + b'"}'
STAMP = "%Y-%m-%dT%H:%M:%SZ"
SEED = """import json
from harness import store_proxy_usage
from harness.store_dialect import connect
c = connect({url!r})
for key, account, spend in {seeds!r}:
    store_proxy_usage.record_usage_on(c, {{
        "key": key, "account_id": account, "host": "host-a", "lane": "lane-1", "run_id": "run-9", "model": "m",
        "input_tokens": 0, "output_tokens": 0, "status": 200, "spend_usd": spend, "used_at": {used_at!r}}})
print(json.dumps(True))
"""
READ = """import json
from harness.store_dialect import connect
c = connect({url!r})
print(json.dumps([list(r) for r in c.query_all("SELECT account_id FROM proxy_usage WHERE run_id = 'unknown'")]))
"""


def test_requests_go_to_the_account_with_headroom_and_stop_when_every_account_is_at_its_stop(sandbox, tmp_path):
    env = listed_env(sandbox)
    now = datetime.now(UTC)
    window = {"ceiling_usd": 10.0, "window_start": (now - timedelta(hours=50)).strftime(STAMP), "window_hours": 100}
    tokens = tmp_path / "tokens.json"
    accounts = write_accounts(tmp_path, [
        {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-key-a", **window},
        {"id": "claude-b", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-key-b", **window},
    ])
    token = _enroll(sandbox, env, tokens)
    used_at = (now - timedelta(hours=1)).strftime(STAMP)

    def seed(*seeds: tuple[str, str, float]) -> None:
        sandbox.python_json(SEED.format(url=sandbox.store_url, seeds=list(seeds), used_at=used_at))

    seed(("s1", "claude-a", 4.0), ("s2", "claude-b", 1.0))
    with usage_upstream() as (upstream, hits), _serving(sandbox.install, env, accounts, tokens, upstream, cwd=sandbox.home) as port:
        first = _post(port, token, body=MODEL_BODY)
        first.read()
        assert first.status == 200 and hits == ["sk-fake-key-b"]
        deadline = time.monotonic() + READY_TIMEOUT_S
        rows = sandbox.python_json(READ.format(url=sandbox.store_url))
        while not rows and time.monotonic() < deadline:
            time.sleep(0.2)
            rows = sandbox.python_json(READ.format(url=sandbox.store_url))
        assert rows == [["claude-b"]]

        seed(("s3", "claude-a", 6.0), ("s4", "claude-b", 9.0))
        refused = _post(port, token, body=LARGE_BODY)  # a body past the socket buffers: the refusal must still be read
        status, body = refused.status, refused.read()
        time.sleep(1.0)
        after = sandbox.python_json(READ.format(url=sandbox.store_url))

    message = json.loads(body)["error"]
    assert status == 429 and "usage limit" in message and "claude-a" in message and "claude-b" in message
    assert hits == ["sk-fake-key-b"]
    assert after == [["claude-b"]]
