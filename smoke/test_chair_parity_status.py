"""C6, end to end: `cox chair parity` (§5.3 step 3) and `cox chair status` (§5.4 step 5), against a real Postgres.

The C5 parity smoke's seed (something due for housekeeping, quarantine and decompose) goes into the sandbox's store,
which is then copied, as an operator restores a dump into a throwaway store. `cox chair parity --store-url <copy>`
runs the tick and every worker dry against the copy and reports a match; pointed at the profile's own store it
refuses, under its own URL or another port or query string onto it, and so it does with the live workspace. `cox chair status` with every kind listed names every lease and exits 1 while a listed kind has no worker;
with a real housekeeping worker running it shows that lease live, held by that worker. Nothing is stubbed.
"""

from __future__ import annotations

import contextlib
import json
import re
import socket
import socketserver
import subprocess
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import pytest

from smoke import plan
from smoke.test_chair_queue_parity import KINDS, _list, _seed

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def restored(sandbox, session_databases):
    """A copy of the sandbox's store under a name of the same session, dropped at the end."""
    _seed(sandbox)
    source = sandbox.store_url.rsplit("/", 1)[1].split("?")[0]
    name = f"{source[:58]}_copy"
    session_databases.copy(name, source)
    try:
        yield plan.with_database(sandbox.store_url, name)
    finally:
        session_databases.drop(name)


def test_parity_against_a_restored_copy_matches_kind_by_kind_and_refuses_the_live_store(sandbox, restored):
    done = sandbox.cox("chair", "parity", "--store-url", restored, timeout=900)
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert "parity: match" in out, out
    for kind in KINDS:
        assert f"worker {kind}: " in out and f"--kind {kind} --once --dry-run" in out, out
    alone = next(line for line in out.splitlines() if line.startswith("tick alone"))
    for planned in ("housekeeping", "request_triage", "launch_decompose"):
        assert planned in alone, out
    live = sandbox.cox("chair", "parity", "--store-url", sandbox.store_url, timeout=120)
    assert live.returncode == 2 and "refusing" in live.stdout, live.stdout + live.stderr
    ws = sandbox.cox("chair", "parity", "--store-url", restored, "--workspace", str(sandbox.workspace), timeout=120)
    assert ws.returncode == 2 and "is this profile's own workspace" in ws.stdout, ws.stdout + ws.stderr


def _with_query(url: str, query: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(query=f"{parts.query}&{query}" if parts.query else query))


def _with_port(url: str, port: int) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(netloc=f"{parts.netloc.rsplit(':', 1)[0]}:{port}"))


class Forward(socketserver.ThreadingTCPServer):
    """A second port onto the same Postgres server: every connection is relayed byte for byte."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, target: tuple[str, int]) -> None:
        self.target = target
        super().__init__(("127.0.0.1", 0), _Relay)


class _Relay(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        upstream = socket.create_connection(self.server.target)  # type: ignore[attr-defined]

        def pump(src: socket.socket, dst: socket.socket) -> None:
            try:
                while data := src.recv(65536):
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    dst.shutdown(socket.SHUT_WR)

        back = threading.Thread(target=pump, args=(upstream, self.request), daemon=True)
        back.start()
        pump(self.request, upstream)
        back.join(timeout=30)
        upstream.close()


def test_parity_refuses_the_live_store_under_another_port_or_query_string(sandbox, restored):
    """C6: the live store is recognised by what it is (the server's system identifier and the database), not by its
    URL's text, so a second port onto the same server or an added query string is still refused; the restored copy,
    another database on the same server, is not."""
    parts = urlsplit(sandbox.store_url)
    forward = Forward((parts.hostname or "127.0.0.1", parts.port or 5432))
    threading.Thread(target=forward.serve_forever, daemon=True).start()
    try:
        for url in (_with_query(sandbox.store_url, "application_name=parity"),
                    _with_port(sandbox.store_url, forward.server_address[1])):
            assert url != sandbox.store_url
            done = sandbox.cox("chair", "parity", "--store-url", url, timeout=120)
            assert done.returncode == 2, (url, done.stdout + done.stderr)
            assert "is the store this profile uses (the same database on the same server)" in done.stdout, done.stdout
        moved = sandbox.cox("chair", "parity", "--store-url", _with_port(restored, forward.server_address[1]), timeout=900)
        assert moved.returncode == 0 and "parity: match" in moved.stdout, moved.stdout + moved.stderr
    finally:
        forward.shutdown()
        forward.server_close()


def _declare_cartridge(sandbox, text: str) -> None:
    """A team cartridge with this body, named by the profile, and no policy.pacing.json."""
    cartridges = sandbox.home / "cartridges"
    (cartridges / "smoke").mkdir(parents=True)
    (cartridges / "smoke" / "cartridge.yaml").write_text(text, encoding="utf-8")
    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + f"cartridges_dir: {cartridges}\n", encoding="utf-8")
    assert not (sandbox.workspace / "runs" / "policy.pacing.json").exists()


def _declare_weekly_stop(sandbox, fraction: float) -> None:
    _declare_cartridge(sandbox, f"policy:\n  pacing:\n    weekly_hard_stop_fraction: {fraction}\n")


def _pacing_file(sandbox, fraction: float):
    path = sandbox.workspace / "runs" / "policy.pacing.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"weekly_hard_stop_fraction": fraction}), encoding="utf-8")
    return path


def _doctor_pacing(sandbox) -> tuple[int, dict | None]:
    done = sandbox.cox("setup", "doctor", "--json", timeout=300)
    return done.returncode, next((r for r in json.loads(done.stdout)["rows"] if r["check"] == "pacing"), None)


def test_a_stale_file_disagreeing_with_the_cartridge_loses_warns_and_is_never_rewritten(sandbox):
    _declare_weekly_stop(sandbox, 0.98)
    base_code, row = _doctor_pacing(sandbox)
    assert row is not None and "warn" not in row, row
    path = _pacing_file(sandbox, 0.93)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    status = sandbox.cox("chair", "status")
    assert "weekly stop: 98% (cartridge)" in status.stdout.splitlines(), status.stdout
    code, row = _doctor_pacing(sandbox)
    assert row is not None and row["warn"] is True and row["ok"] is True, row
    assert "cartridge 0.98 wins over policy.pacing.json 0.93" in row["detail"], row
    assert code == base_code
    other = sandbox.home / "other-runs"
    other.mkdir()
    assess = sandbox.cox("usage", "assess", "--runs-dir", str(other), timeout=300)
    assert "Traceback" not in assess.stdout + assess.stderr, assess.stdout + assess.stderr
    assert not (other / "policy.pacing.json").exists()
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_a_chair_run_tick_enforces_the_cartridge_weekly_stop_with_no_file(sandbox):
    """The verdict path of the 2026-12-01 incident: the tick's own limits line carries the cartridge's 98%, not 93%."""
    _declare_weekly_stop(sandbox, 0.98)
    done = sandbox.cox("chair", "run", "--once", "--dry-run", timeout=180)
    out = done.stdout + done.stderr
    assert done.returncode == 0, out
    assert re.search(r"weekly \d+%/98%", out), out
    assert not re.search(r"weekly \d+%/93%", out), out
    assert not (sandbox.workspace / "runs" / "policy.pacing.json").exists()


def test_a_file_alone_holding_the_weekly_stop_is_named_as_the_file_and_warned_about(sandbox):
    _declare_cartridge(sandbox, "policy:\n  dispatch:\n    max_in_flight: 2\n")
    base_code, _ = _doctor_pacing(sandbox)
    path = _pacing_file(sandbox, 0.98)
    status = sandbox.cox("chair", "status")
    assert "weekly stop: 98% (file)" in status.stdout.splitlines(), status.stdout
    code, row = _doctor_pacing(sandbox)
    assert row is not None and row["warn"] is True and row["ok"] is True, row
    assert "comes from policy.pacing.json alone" in row["detail"], row
    assert code == base_code
    assert json.loads(path.read_text(encoding="utf-8")) == {"weekly_hard_stop_fraction": 0.98}


def test_a_cartridge_weekly_stop_that_does_not_parse_is_named_the_default_and_warned_about(sandbox):
    _declare_cartridge(sandbox, "policy:\n  pacing:\n    weekly_hard_stop_fraction: '98%'\n")
    base_code, _ = _doctor_pacing(sandbox)
    status = sandbox.cox("chair", "status")
    assert "weekly stop: 93% (default, cartridge value '98%' ignored)" in status.stdout.splitlines(), status.stdout
    code, row = _doctor_pacing(sandbox)
    assert row is not None and row["warn"] is True and row["ok"] is True, row
    assert "'98%' in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93" in row["detail"], row
    assert code == base_code


def test_a_cartridge_weekly_stop_outside_zero_to_one_is_named_the_default_and_warned_about(sandbox):
    _declare_weekly_stop(sandbox, 98)
    base_code, _ = _doctor_pacing(sandbox)
    status = sandbox.cox("chair", "status")
    assert "weekly stop: 93% (default, cartridge value 98 ignored)" in status.stdout.splitlines(), status.stdout
    code, row = _doctor_pacing(sandbox)
    assert row is not None and row["warn"] is True and row["ok"] is True, row
    assert "98 in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93" in row["detail"], row
    assert code == base_code


def test_a_cartridge_weekly_stop_that_does_not_parse_leaves_a_valid_file_stop_in_effect(sandbox):
    _declare_cartridge(sandbox, "policy:\n  pacing:\n    weekly_hard_stop_fraction: '98%'\n")
    _pacing_file(sandbox, 0.95)
    status = sandbox.cox("chair", "status")
    assert "weekly stop: 95% (file, cartridge value '98%' ignored)" in status.stdout.splitlines(), status.stdout
    _, row = _doctor_pacing(sandbox)
    assert row is not None and row["warn"] is True, row
    assert "so the verdict enforces the file's 0.95 and not the default" in row["detail"], row


def test_status_names_every_lease_and_says_which_listed_kind_has_no_worker(sandbox):
    _list(sandbox, ", ".join(KINDS))
    _declare_weekly_stop(sandbox, 0.98)
    none = sandbox.cox("chair", "status")
    assert none.returncode == 1, none.stdout + none.stderr
    assert "chair.queues: housekeeping, watch, quarantine, decompose, launch" in none.stdout
    assert all(f"chair:{kind} (listed): no lease row" in none.stdout for kind in KINDS), none.stdout
    assert "NOT RUNNING: housekeeping, watch, quarantine, decompose, launch" in none.stdout
    assert "weekly stop: 98% (cartridge)" in none.stdout.splitlines(), none.stdout

    argv = [str(sandbox.install.cox), "chair", "worker", "--kind", "housekeeping", "--settle", "0"]
    worker = subprocess.Popen(argv, env=sandbox.env, cwd=sandbox.home, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines: list[str] = []
    threading.Thread(target=lambda: lines.extend(l.rstrip() for l in worker.stdout or []), daemon=True).start()
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and not any("holds chair:housekeeping" in l for l in lines):
            time.sleep(0.1)
        assert any("holds chair:housekeeping" in l for l in lines), lines
        some = sandbox.cox("chair", "status")
    finally:
        worker.terminate()
        worker.wait(timeout=30)
    assert some.returncode == 1, some.stdout
    line = next(l for l in some.stdout.splitlines() if "chair:housekeeping (listed)" in l)
    assert ": live, held by housekeeping-" in line and "beat " in line and "expires in " in line, some.stdout
    assert "NOT RUNNING: watch, quarantine, decompose, launch" in some.stdout
