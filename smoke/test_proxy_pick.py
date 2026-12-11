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
import select
import subprocess
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

READY_TIMEOUT_S = 60
LISTENING = "proxy: listening on http://127.0.0.1:"
USAGE = {"model": "claude-sonnet-4-5", "usage": {"input_tokens": 1000, "output_tokens": 500}}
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


@contextmanager
def _fake_upstream():
    hits: list[str] = []

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            hits.append(self.headers.get("x-api-key", ""))
            body = json.dumps(USAGE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", hits
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _serving(sandbox, env: dict[str, str], accounts: Path, tokens: Path, upstream: str):
    proc = subprocess.Popen(
        [str(sandbox.install.cox), "proxy", "serve", "--accounts", str(accounts), "--tokens", str(tokens),
         "--port", "0", "--upstream", upstream],
        env=env, cwd=sandbox.home, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        ready, _, _ = select.select([proc.stdout], [], [], READY_TIMEOUT_S)
        line = proc.stdout.readline() if ready else ""
        assert line.startswith(LISTENING), f"no listening line: {line!r} {proc.poll()}"
        yield f"http://127.0.0.1:{int(line.rsplit(':', 1)[1])}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _post(url: str, token: str) -> tuple[int, str]:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    request = urllib.request.Request(f"{url}/claude/v1/messages", b'{"model": "claude-sonnet-4-5"}', headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()


def test_requests_go_to_the_account_with_headroom_and_stop_when_every_account_is_at_its_stop(sandbox, tmp_path):
    env = {k: v for k, v in sandbox.env.items() if not k.startswith(("ANTHROPIC", "CLAUDE", "COX_PROXY"))}
    now = datetime.now(UTC)
    window = {"ceiling_usd": 10.0, "window_start": (now - timedelta(hours=50)).strftime(STAMP), "window_hours": 100}
    accounts, tokens = tmp_path / "accounts.json", tmp_path / "tokens.json"
    entries = [
        {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-key-a", **window},
        {"id": "claude-b", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-key-b", **window},
    ]
    accounts.write_text(json.dumps({"accounts": entries}), encoding="utf-8")
    os.chmod(accounts, 0o600)
    upserted = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", "upsert", "host-a",
                               "--ssh", "host-a", "--capacity", "1", "--by", "smoke")
    assert upserted.returncode == 0, upserted.stdout + upserted.stderr
    enrolled = subprocess.run(
        [str(sandbox.install.cox), "proxy", "enroll", "host-a", "--tokens", str(tokens), "--host-store",
         sandbox.store_url], env=env, cwd=sandbox.home, capture_output=True, text=True, timeout=120, check=False)
    assert enrolled.returncode == 0, enrolled.stderr
    token = enrolled.stdout.strip()
    used_at = (now - timedelta(hours=1)).strftime(STAMP)

    def seed(*seeds: tuple[str, str, float]) -> None:
        sandbox.python_json(SEED.format(url=sandbox.store_url, seeds=list(seeds), used_at=used_at))

    seed(("s1", "claude-a", 4.0), ("s2", "claude-b", 1.0))
    with _fake_upstream() as (upstream, hits), _serving(sandbox, env, accounts, tokens, upstream) as url:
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
