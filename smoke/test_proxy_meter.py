"""`cox proxy serve` meters what it forwards: one `proxy_usage` row per request, in the sandbox store.

A fake upstream reports Claude usage; the proxy is the installed command, serving with `--upstream` at the fake. One
request carries `x-cox-run: <lane>/<run id>` and one does not. The rows hold the account, host, lane, run, token counts
and priced spend, and the spend summed over the window is the priced tokens.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

READY_TIMEOUT_S = 60
LISTENING = "proxy: listening on http://127.0.0.1:"
USAGE = {"model": "claude-sonnet-4-5", "usage": {"input_tokens": 1000, "output_tokens": 500}}
# 1000 input and 500 output tokens at the sonnet rates, 3.00 and 15.00 USD per million.
PRICED = 0.0105
READ = """import json
from harness.store_dialect import connect
c = connect({url!r})
rows = c.query_all("SELECT account_id, host, lane, run_id, model, input_tokens, output_tokens, status, spend_usd "
                   "FROM proxy_usage ORDER BY lane")
print(json.dumps([list(r) for r in rows]))
"""


class _Upstream(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.dumps(USAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


@contextmanager
def _fake_upstream():
    server = HTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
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


def _post(url: str, token: str, run: str | None) -> int:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    request = urllib.request.Request(f"{url}/claude/v1/messages", b'{"model": "claude-sonnet-4-5"}', headers)
    if run is not None:
        request.add_header("x-cox-run", run)
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()
        return response.status


def test_a_request_through_the_proxy_leaves_one_priced_row_per_account_lane_and_run(sandbox, tmp_path):
    env = {k: v for k, v in sandbox.env.items() if not k.startswith(("ANTHROPIC", "CLAUDE", "COX_PROXY"))}
    accounts, tokens = tmp_path / "accounts.json", tmp_path / "tokens.json"
    account = {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-account-key-a"}
    accounts.write_text(json.dumps({"accounts": [account]}), encoding="utf-8")
    os.chmod(accounts, 0o600)
    upserted = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", "upsert", "host-a",
                               "--ssh", "host-a", "--capacity", "1", "--by", "smoke")
    assert upserted.returncode == 0, upserted.stdout + upserted.stderr
    enrolled = subprocess.run(
        [str(sandbox.install.cox), "proxy", "enroll", "host-a", "--tokens", str(tokens), "--host-store",
         sandbox.store_url], env=env, cwd=sandbox.home, capture_output=True, text=True, timeout=120, check=False)
    assert enrolled.returncode == 0, enrolled.stderr
    token = enrolled.stdout.strip()

    with _fake_upstream() as upstream, _serving(sandbox, env, accounts, tokens, upstream) as url:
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
