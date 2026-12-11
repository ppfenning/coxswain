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
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from smoke.test_proxy_forward import READY_TIMEOUT_S, _enroll, _serving, listed_env, usage_upstream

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


def _post(url: str, token: str) -> tuple[int, str]:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    request = urllib.request.Request(f"{url}/claude/v1/messages", b'{"model": "claude-sonnet-4-5"}', headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()


def test_requests_go_to_the_account_with_headroom_and_stop_when_every_account_is_at_its_stop(sandbox, tmp_path):
    env = listed_env(sandbox)
    now = datetime.now(UTC)
    window = {"ceiling_usd": 10.0, "window_start": (now - timedelta(hours=50)).strftime(STAMP), "window_hours": 100}
    accounts, tokens = tmp_path / "accounts.json", tmp_path / "tokens.json"
    entries = [
        {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-key-a", **window},
        {"id": "claude-b", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-key-b", **window},
    ]
    accounts.write_text(json.dumps({"accounts": entries}), encoding="utf-8")
    os.chmod(accounts, 0o600)
    token = _enroll(sandbox, env, tokens)
    used_at = (now - timedelta(hours=1)).strftime(STAMP)

    def seed(*seeds: tuple[str, str, float]) -> None:
        sandbox.python_json(SEED.format(url=sandbox.store_url, seeds=list(seeds), used_at=used_at))

    seed(("s1", "claude-a", 4.0), ("s2", "claude-b", 1.0))
    with usage_upstream() as (upstream, hits), _serving(sandbox.install, env, accounts, tokens, upstream, cwd=sandbox.home) as port:
        url = f"http://127.0.0.1:{port}"
        status, _ = _post(url, token)
        assert status == 200 and hits == ["sk-fake-key-b"]
        deadline = time.monotonic() + READY_TIMEOUT_S
        rows = sandbox.python_json(READ.format(url=sandbox.store_url))
        while not rows and time.monotonic() < deadline:
            time.sleep(0.2)
            rows = sandbox.python_json(READ.format(url=sandbox.store_url))
        assert rows == [["claude-b"]]

        seed(("s3", "claude-a", 6.0), ("s4", "claude-b", 9.0))
        status, body = _post(url, token)
        time.sleep(1.0)
        after = sandbox.python_json(READ.format(url=sandbox.store_url))

    message = json.loads(body)["error"]
    assert status == 429 and "usage limit" in message and "claude-a" in message and "claude-b" in message
    assert hits == ["sk-fake-key-b"]
    assert after == [["claude-b"]]
