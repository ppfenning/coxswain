"""`cox host beat` on a host that names a proxy, run as the installed command against a real `cox proxy serve`.

With the proxy up and the host's token enrolled, the beat records the proxy as reachable and enrolled with each
account's validity. With the proxy stopped, the same beat records the host's login as not ok with the reason
`proxy unreachable`, which is the record that holds the host's claims. A beat with no proxy variables records no proxy.
The chair's login pass, run after each beat through the edge `cox chair` wires, keeps what the beat's proxy record says
on a host with no login of its own: claimable while the proxy answers, held once it is stopped. A host that sets only
one of the two variables is held by the beat and the chair even when a local token file would pass the old check.
"""

from __future__ import annotations

import json
import os
import select
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

READY_TIMEOUT_S = 60
LISTENING = "proxy: listening on http://127.0.0.1:"
# The chair's login pass for one host, run the way the chair loop runs it: the `check_login` edge `edge_deps` wires.
CHECK_LOGIN = """import json
from pathlib import Path
from agent_tools import chair_exec, chair_login_watch

ws = Path({workspace!r})
deps = chair_exec.edge_deps(
    ws / "runs", ws, "smoke", 1, run_id=lambda a: "", repo_for=lambda a: "", record=lambda r: None, host="smoke",
    harness_python="",
)
row = deps.check_login({name!r})
print(json.dumps({{"versions": chair_login_watch.versions_of(row), "blocked": sorted(chair_login_watch.login_blocked([row]))}}))
"""


def _env(sandbox) -> dict[str, str]:
    """The sandbox's environment with no provider login and no proxy variables."""
    drop = ("ANTHROPIC", "CLAUDE", "COX_PROXY")
    return {k: v for k, v in sandbox.env.items() if not k.startswith(drop)}


def _run(sandbox, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(sandbox.install.cox), *args], env=env, cwd=sandbox.home, capture_output=True,
                          text=True, timeout=120, check=False)


def _upsert(sandbox, name: str) -> None:
    done = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", "upsert", name,
                           "--ssh", name, "--capacity", "1", "--by", "smoke")
    assert done.returncode == 0, done.stdout + done.stderr


def _row(sandbox, name: str) -> dict:
    done = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", "list")
    assert done.returncode == 0, done.stderr
    return next(row for row in json.loads(done.stdout) if row["name"] == name)


def _accounts_file(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.json"
    account = {"id": "claude-a", "provider": "claude", "kind": "api_key", "api_key": "sk-fake-account-key-a"}
    path.write_text(json.dumps({"accounts": [account]}), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


@contextmanager
def _serving(sandbox, env: dict[str, str], accounts: Path, tokens: Path):
    """`cox proxy serve` on a free loopback port; yields its URL once the command says it is listening."""
    proc = subprocess.Popen(
        [str(sandbox.install.cox), "proxy", "serve", "--accounts", str(accounts), "--tokens", str(tokens),
         "--port", "0"],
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


def test_a_beat_records_the_proxy_live_and_then_the_host_login_lost_once_it_is_stopped(sandbox, tmp_path):
    env, tokens = _env(sandbox), tmp_path / "tokens.json"
    this_host = socket.gethostname()
    _upsert(sandbox, this_host)
    _upsert(sandbox, "host-a")
    enrolled = _run(sandbox, env, "proxy", "enroll", "host-a", "--tokens", str(tokens), "--host-store", sandbox.store_url)
    assert enrolled.returncode == 0, enrolled.stderr
    beat_env = {**env, "COX_PROXY_TOKEN": enrolled.stdout.strip()}

    with _serving(sandbox, env, _accounts_file(tmp_path), tokens) as url:
        live = _run(sandbox, {**beat_env, "COX_PROXY_URL": url}, "host", "beat")
        assert live.returncode == 0, live.stdout + live.stderr
        versions = _row(sandbox, this_host)["versions_json"]
        assert versions["proxy"] == {
            "reachable": True, "enrolled": True, "error": None,
            "accounts": [{"id": "claude-a", "login_valid": True, "reason": None}],
        }
        assert versions.get("login_ok") is not False

    down = _run(sandbox, {**beat_env, "COX_PROXY_URL": url}, "host", "beat")
    assert down.returncode == 0, down.stdout + down.stderr
    versions = _row(sandbox, this_host)["versions_json"]
    assert (versions["login_ok"], versions["reason"]) == (False, "proxy unreachable")
    assert versions["proxy"]["reachable"] is False


def _chair_login_pass(sandbox, name: str) -> dict:
    return sandbox.python_json(CHECK_LOGIN.format(workspace=str(sandbox.workspace), name=name))


def test_the_chair_login_pass_on_a_host_with_no_login_keeps_the_proxy_records_verdict(sandbox, tmp_path):
    env, tokens = _env(sandbox), tmp_path / "tokens.json"
    this_host = socket.gethostname()
    _upsert(sandbox, this_host)
    enrolled = _run(sandbox, env, "proxy", "enroll", this_host, "--tokens", str(tokens), "--host-store", sandbox.store_url)
    assert enrolled.returncode == 0, enrolled.stderr
    beat_env = {**env, "COX_PROXY_TOKEN": enrolled.stdout.strip()}

    with _serving(sandbox, env, _accounts_file(tmp_path), tokens) as url:
        live = _run(sandbox, {**beat_env, "COX_PROXY_URL": url}, "host", "beat")
        assert live.returncode == 0, live.stdout + live.stderr
        checked = _chair_login_pass(sandbox, this_host)
        assert (checked["versions"]["login_ok"], checked["versions"]["check"]) == (True, "proxy"), checked
        assert checked["blocked"] == [], checked

    down = _run(sandbox, {**beat_env, "COX_PROXY_URL": url}, "host", "beat")
    assert down.returncode == 0, down.stdout + down.stderr
    checked = _chair_login_pass(sandbox, this_host)
    assert (checked["versions"]["login_ok"], checked["versions"]["reason"]) == (False, "proxy unreachable"), checked
    assert checked["blocked"] == [this_host], checked
    assert _row(sandbox, this_host)["versions_json"]["login_ok"] is False


@pytest.mark.parametrize("half", [{"COX_PROXY_URL": "http://127.0.0.1:9"}, {"COX_PROXY_TOKEN": "fake-host-token"}])
def test_a_half_configured_host_with_a_local_login_is_held_by_the_beat_and_the_chair(sandbox, half):
    this_host = socket.gethostname()
    _upsert(sandbox, this_host)
    token_file = sandbox.home / ".config" / "agent-tools" / "claude-token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text("fake-local-token\n", encoding="utf-8")

    beat = _run(sandbox, {**_env(sandbox), **half}, "host", "beat")
    assert beat.returncode == 0, beat.stdout + beat.stderr
    versions = _row(sandbox, this_host)["versions_json"]
    assert (versions["login_ok"], versions["reason"]) == (False, "proxy half-configured")
    assert versions["proxy"]["configured"] is False

    checked = _chair_login_pass(sandbox, this_host)
    assert (checked["versions"]["login_ok"], checked["versions"]["check"]) == (False, "proxy"), checked
    assert checked["blocked"] == [this_host], checked


def _proxy_row(sandbox) -> dict:
    """The `proxy` row of the installed `cox setup doctor --json`, whatever the other rows say."""
    done = sandbox.cox("setup", "doctor", "--json", timeout=300)
    return next(row for row in json.loads(done.stdout)["rows"] if row["check"] == "proxy")


def test_the_doctor_prints_the_proxy_row_the_last_beat_stored(sandbox, tmp_path):
    env, tokens = _env(sandbox), tmp_path / "tokens.json"
    this_host = socket.gethostname()
    _upsert(sandbox, this_host)
    enrolled = _run(sandbox, env, "proxy", "enroll", this_host, "--tokens", str(tokens), "--host-store", sandbox.store_url)
    assert enrolled.returncode == 0, enrolled.stderr
    beat_env = {**env, "COX_PROXY_TOKEN": enrolled.stdout.strip()}

    with _serving(sandbox, env, _accounts_file(tmp_path), tokens) as url:
        live = _run(sandbox, {**beat_env, "COX_PROXY_URL": url}, "host", "beat")
        assert live.returncode == 0, live.stdout + live.stderr
        assert _proxy_row(sandbox) == {
            "check": "proxy", "ok": True, "detail": "reachable, enrolled, 1 accounts valid (as of last beat)",
        }

    down = _run(sandbox, {**beat_env, "COX_PROXY_URL": url}, "host", "beat")
    assert down.returncode == 0, down.stdout + down.stderr
    row = _proxy_row(sandbox)
    assert row["ok"] is False and "unreachable" in row["detail"] and row["detail"].endswith("(as of last beat)"), row


def test_a_beat_with_no_proxy_variables_records_no_proxy_and_leaves_the_login_alone(sandbox):
    this_host = socket.gethostname()
    _upsert(sandbox, this_host)
    beat = _run(sandbox, _env(sandbox), "host", "beat")
    assert beat.returncode == 0, beat.stdout + beat.stderr
    versions = _row(sandbox, this_host)["versions_json"]
    assert "proxy" not in versions and versions.get("login_ok") is not False
