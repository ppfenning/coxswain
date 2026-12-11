"""`cox setup token status` on a gateway host: no claude-token, and the gateway answering is the login.

The installed `cox` probes a local server standing in for the gateway. Nothing here is a stand-in for `cox` itself.
"""

import dataclasses
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


def _serve(status: int) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(status)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _status(sandbox, status: int):
    server = _serve(status)
    try:
        env = {k: v for k, v in sandbox.env.items() if k != "CLAUDE_CODE_OAUTH_TOKEN"}
        env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
        env["ANTHROPIC_AUTH_TOKEN"] = "dummy-gateway-key"
        done = dataclasses.replace(sandbox, env=env).cox("setup", "token", "status", timeout=120)
    finally:
        server.shutdown()
    return done


def _profile_status(sandbox, status: int):
    """A provider profile that declares `auth: gateway` and names its own variables; the default ones are unset."""
    provider = sandbox.home / ".config" / "agent-tools" / "provider.yaml"
    provider.write_text(
        provider.read_text(encoding="utf-8") + "auth: gateway\nbase_url_env: GW_URL\napi_key_env: GW_KEY\n", encoding="utf-8"
    )
    server = _serve(status)
    try:
        skipped = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")
        env = {k: v for k, v in sandbox.env.items() if k not in skipped}
        env["GW_URL"] = f"http://127.0.0.1:{server.server_port}"
        env["GW_KEY"] = "dummy-gateway-key"
        done = dataclasses.replace(sandbox, env=env).cox("setup", "token", "status", timeout=120)
    finally:
        server.shutdown()
    return done


def test_a_profile_declaring_gateway_auth_probes_the_variables_it_names(sandbox):
    done = _profile_status(sandbox, 200)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout) == {"loggedIn": True, "mode": "gateway", "reason": None}


def test_a_profile_declaring_gateway_auth_reports_a_refused_key_without_the_key(sandbox):
    done = _profile_status(sandbox, 401)
    report = json.loads(done.stdout)
    assert done.returncode == 1
    assert report["loggedIn"] is False
    assert "claude gateway" in report["reason"]
    assert "dummy-gateway-key" not in report["reason"]


def test_a_gateway_host_with_no_token_file_is_logged_in(sandbox):
    done = _status(sandbox, 200)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout) == {"loggedIn": True, "mode": "gateway", "reason": None}


def test_a_gateway_that_refuses_the_key_is_not_logged_in_and_names_the_gateway(sandbox):
    done = _status(sandbox, 401)
    report = json.loads(done.stdout)
    assert done.returncode == 1
    assert report["loggedIn"] is False
    assert "claude gateway" in report["reason"]
