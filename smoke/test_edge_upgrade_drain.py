"""H10: a real `cox upgrade` on an edge machine drains the hosts row before the units restart and activates it after.

No forge: the machine's origin is a bare git repository on disk (`conftest.local_edge_machine`), so the phase smoke
(`-m "not forge"`) selects this case. The move runs for real: git, `uv sync`, the tool reinstall and the moved
checkout's own doctor. Two stand-ins, since a sandbox has neither: a `gh` that reports CI green for the origin's two
commits, and a `systemctl` that answers for the unit files in the sandbox and reads the hosts row from the store when
`try-restart` is called, so the case sees the row as the restart sees it. One case has the lander's unit file only; the
other has every coxswain unit and shows which units restart between the drain and the activation. A last case gives
`cox upgrade --to <commit>`, the hand path, the same unit files and shows it drains, restarts them and activates too.
"""

import json
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime

import pytest

UPGRADE_TIMEOUT_S = 900
LANDER_UNIT = "[Service]\nExecStart=/bin/true\n\n[Install]\nWantedBy=default.target\n"
# No `coxswain-chair.service`: the moved checkout's doctor fails a required row on that unit's PATH, which a sandbox cannot satisfy.
RESTARTED = ("coxswain-lander.service", "coxswain-phase-worker.service",
             *(f"coxswain-chair@{kind}.service" for kind in ("housekeeping", "watch", "quarantine", "decompose", "launch")))
LEFT_ALONE = ("coxswain-upgrade.service", "coxswain-upgrade.timer", "coxswain-chair-watchdog.service",
              "coxswain-chair-watchdog.timer")

# `systemctl --user <verb> ...` for units that are running: it records the hosts row's state and the units at `try-restart`.
SYSTEMCTL = """#!{python}
import sys

import psycopg

args = sys.argv[1:]
units = [a for a in args if a.endswith(".service")]
if args[1] == "is-active":
    print("\\n".join("active" for _ in units))
elif args[1] == "show":
    print("\\n".join("NeedDaemonReload=no" for _ in units))
elif args[1] == "try-restart":
    with psycopg.connect({url!r}, connect_timeout=10) as conn:
        state = conn.execute("SELECT state FROM hosts WHERE name = %s", ({host!r},)).fetchone()[0]
    with open({log!r}, "a", encoding="utf-8") as out:
        out.write(" ".join(["restart", state, *units]) + "\\n")
"""

# `gh run list ... --json headSha,status,conclusion`: one passing push run per commit.
GH = """#!{python}
print({runs!r})
"""


def _sql(url: str, statement: str, *args: object) -> list[tuple]:
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(url, connect_timeout=10, autocommit=True) as conn:
        cursor = conn.execute(statement, args)
        return cursor.fetchall() if cursor.description else []


def _host_state(url: str, host: str) -> str:
    return _sql(url, "SELECT state FROM hosts WHERE name = %s", host)[0][0]


def _script(path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _prepare(machine, unit_files: tuple[str, ...] = ("coxswain-lander.service",), text: str = LANDER_UNIT) -> tuple[str, str, object]:
    """A file of `text` per `unit_files`, the `systemctl` and `gh` stand-ins and an active hosts row; returns (store url, host, restart log)."""
    sandbox, url, host = machine.sandbox, machine.sandbox.store_url, socket.gethostname()
    base, newer = machine.origin.base, machine.origin.newer
    unit_dir = sandbox.home / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    for name in unit_files:
        (unit_dir / name).write_text(text, encoding="utf-8")
    log = sandbox.home / "systemctl.log"
    _script(sandbox.home / ".local" / "bin" / "systemctl", SYSTEMCTL.format(python=sys.executable, url=url, host=host, log=str(log)))
    runs = json.dumps([{"headSha": sha, "status": "completed", "conclusion": "success"} for sha in (newer, base)])
    _script(sandbox.home / ".local" / "bin" / "gh", GH.format(python=sys.executable, runs=runs))
    added = sandbox.harness("harness.store_cli", "host", "upsert", host, "--ssh", host, "--capacity", "1", "--by", "smoke",
                            "--store-url", url)
    assert added.returncode == 0, added.stdout + added.stderr
    assert _host_state(url, host) == "active"
    return url, host, log


def _cox_upgrade(sandbox) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(sandbox.home / ".local" / "bin" / "cox"), "upgrade"], env=sandbox.env, cwd=sandbox.home,
                          capture_output=True, text=True, timeout=UPGRADE_TIMEOUT_S)


def test_a_run_that_moves_nothing_activates_a_row_the_killed_upgrade_left_draining_and_leaves_an_operators(local_edge_machine):
    machine = local_edge_machine
    sandbox = machine.sandbox
    url, host, _log = _prepare(machine)
    first = _cox_upgrade(sandbox)  # no live claim: moves to `newer`, so the next run finds head == target
    assert first.returncode == 0, first.stdout + first.stderr
    assert machine.head() == machine.origin.newer
    # An upgrade killed after its move and sync left the row draining, written by the edge upgrade.
    _sql(url, "UPDATE hosts SET state = 'draining', updated_by = 'edge-upgrade' WHERE name = %s", host)
    again = _cox_upgrade(sandbox)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "nothing to do" in again.stdout
    assert _host_state(url, host) == "active"
    assert f"edge: host {host} is active again" in again.stdout
    _sql(url, "UPDATE hosts SET state = 'draining', updated_by = 'operator' WHERE name = %s", host)
    held = _cox_upgrade(sandbox)
    assert held.returncode == 0, held.stdout + held.stderr
    assert _host_state(url, host) == "draining"


def test_the_host_is_draining_when_the_units_restart_and_active_after_and_a_live_claim_is_waited_for(local_edge_machine):
    machine = local_edge_machine
    sandbox = machine.sandbox
    base, newer = machine.origin.base, machine.origin.newer
    url, host, log = _prepare(machine)
    # A lane live on this host, as a worker's run holds it: an unexpired lease and a run row naming the host.
    now = datetime.now(UTC).isoformat()
    _sql(url, "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES ('runs:claim', 'smoke', 1, %s, "
              "'9999-12-31T00:00:00+00:00')", now)
    _sql(url, "INSERT INTO runs (run_id, launched_at, started_at, status, host) VALUES ('claim-1', %s, %s, 'running', %s)",
         now, now, host)

    upgrade = subprocess.Popen([str(sandbox.home / ".local" / "bin" / "cox"), "upgrade"], env=sandbox.env, cwd=sandbox.home,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + UPGRADE_TIMEOUT_S
        while _host_state(url, host) != "draining":
            assert upgrade.poll() is None and time.monotonic() < deadline, "the upgrade never drained the host: " + (
                upgrade.stdout.read() if upgrade.poll() is not None else "still running")
            time.sleep(1)
        assert upgrade.poll() is None  # the row is draining and the claim is live: nothing may have moved or restarted
        assert machine.head() == base
        assert not log.exists()
        _sql(url, "UPDATE leases SET expires_at = '1970-01-01T00:00:00+00:00' WHERE name = 'runs:claim'")  # the lane ends
        output, _ = upgrade.communicate(timeout=UPGRADE_TIMEOUT_S)
    finally:
        if upgrade.poll() is None:
            upgrade.kill()
            upgrade.wait()

    assert upgrade.returncode == 0, output
    assert f"edge: upgraded {base[:12]} -> {newer[:12]}" in output
    assert machine.head() == newer
    assert log.read_text(encoding="utf-8").splitlines() == ["restart draining coxswain-lander.service"]
    assert _host_state(url, host) == "active"
    assert f"edge: host {host} is active again" in output


def test_every_coxswain_unit_restarts_while_the_host_drains_and_the_upgrades_own_and_the_watchdogs_are_left_alone(
    local_edge_machine,
):
    machine = local_edge_machine
    url, host, log = _prepare(machine, (*RESTARTED[:2], "coxswain-chair@.service", *LEFT_ALONE))
    done = _cox_upgrade(machine.sandbox)
    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    assert machine.head() == machine.origin.newer
    # One restart, of every unit found, while the row was draining; the upgrade's own and the watchdog's are not in it.
    assert log.read_text(encoding="utf-8").splitlines() == [" ".join(["restart", "draining", *RESTARTED])]
    assert _host_state(url, host) == "active"
    assert f"edge: host {host} is active again" in output


def test_a_hand_upgrade_restarts_every_unit_file_and_leaves_the_host_active(local_edge_machine):
    # `--to` on an edge profile takes the hand path (`_upgrade_hand`), not the edge one; the same stand-ins log the restart.
    machine = local_edge_machine
    url, host, log = _prepare(machine, (*RESTARTED[:2], "coxswain-chair@.service", *LEFT_ALONE))
    newer = machine.origin.newer

    done = machine.cox("upgrade", "--to", newer, timeout=UPGRADE_TIMEOUT_S)

    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    assert machine.head() == newer
    # One restart of every unit found, made while the row was draining, then the row active again.
    assert log.read_text(encoding="utf-8").splitlines() == [" ".join(["restart", "draining", *RESTARTED])]
    assert _host_state(url, host) == "active"
    assert f"edge: host {host} is active again" in output
    assert not machine.record.exists()  # a hand upgrade writes no edge record
