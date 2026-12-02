"""H5, end to end: a real `cox upgrade` on an edge machine rolls back on a failing required doctor row and not on an
advisory one, and rolls back past a store migration the newer commit adds when that migration is additive (F0).

The machine is installed as `cox setup install` lays a home out (`conftest.edge_machine`): its checkout is this tree,
cloned from the sandbox forge at the older of two commits on main, its venv synced by uv and `cox` a uv tool editable
from it. Both commits are reported green on the forge, so the upgrade's CI query (`forge_forgejo.green_commits`, picked
for an origin on the forge's host) chooses the newer one. The move runs for real: git, `uv sync`, the tool reinstall
and the moved checkout's own doctor. Nothing is stubbed. No chair or lander unit file exists, so no unit restarts,
except in the drain case, which lays down a lander unit file and a `systemctl` that answers for it: the one stand-in,
since a sandbox has no user service manager. That `systemctl` reads the hosts row from the store when `try-restart` is
called, so the case sees the row as the restart sees it.
"""

import json
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime

import pytest

from agent_tools.upgrade_drain import POLL_S as DRAIN_POLL_S
from smoke import plan

pytestmark = pytest.mark.forge

UPGRADE_TIMEOUT_S = 900
LANDER_UNIT = "[Service]\nExecStart=/bin/true\n\n[Install]\nWantedBy=default.target\n"

# `systemctl --user <verb> ...` for one lander unit that is running: it records the hosts row's state at `try-restart`.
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
        out.write("restart " + state + "\\n")
"""


def _record(machine) -> dict:
    return json.loads(machine.record.read_text(encoding="utf-8"))


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]  # closed once the probe is: nothing listens there


def test_an_advisory_doctor_failure_does_not_roll_the_upgrade_back(edge_machine):
    # The sandbox has no token file, so the doctor's `claude token` row fails; that row is advisory.
    assert not (edge_machine.sandbox.home / ".config" / "agent-tools" / "claude-token").exists()
    base, newer = edge_machine.origin.base, edge_machine.origin.newer
    assert edge_machine.head() == base

    done = edge_machine.cox("upgrade", timeout=UPGRADE_TIMEOUT_S)

    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    assert f"the newest green commit on main is {newer[:12]}" in output
    assert "warning: doctor advisory rows failed (not rolled back)" in output
    assert "claude token" in output
    assert f"edge: upgraded {base[:12]} -> {newer[:12]}" in output
    assert edge_machine.head() == newer
    assert (edge_machine.checkout / "smoke-edge.txt").is_file()
    record = _record(edge_machine)
    assert (record["previous"], record["chosen"], record["outcome"]) == (base, newer, "upgraded")


def test_a_required_doctor_failure_rolls_the_upgrade_back(edge_machine):
    # The store the provider profile names is on a port nothing listens on: the doctor's store rows fail, and an
    # upgrade requires them.
    provider = edge_machine.sandbox.home / ".config" / "agent-tools" / "provider.yaml"
    provider.write_text(plan.provider_profile_text(plan.closed_port_url(edge_machine.sandbox.store_url, _closed_port())),
                        encoding="utf-8")
    base, newer = edge_machine.origin.base, edge_machine.origin.newer

    done = edge_machine.cox("upgrade", timeout=UPGRADE_TIMEOUT_S)

    output = done.stdout + done.stderr
    assert done.returncode == 1, output
    assert "doctor required rows failed" in output
    assert f"edge: rolled back {newer[:12]} -> {base[:12]}" in output
    assert edge_machine.head() == base
    assert not (edge_machine.checkout / "smoke-edge.txt").exists()
    record = _record(edge_machine)
    assert (record["previous"], record["chosen"], record["outcome"]) == (base, newer, "rolled_back")
    assert "store" in record["detail"]

    # The next run holds the rolled-back commit rather than trying it again every tick.
    again = edge_machine.cox("upgrade", timeout=UPGRADE_TIMEOUT_S)
    assert again.returncode == 0, again.stdout + again.stderr
    assert f"edge: {newer[:12]} was rolled back or failed" in again.stdout
    assert edge_machine.head() == base


def test_a_hand_run_upgrade_reads_the_forge_settings_from_the_units_env_file(edge_machine):
    # The forge's address and token are only in the env file the units read, not in the shell: as over ssh. The upgrade
    # itself needs them (its CI query picks Forgejo by FORGEJO_BASE_URL and reads with FORGEJO_TOKEN), before any doctor.
    names = (plan.FORGEJO_BASE_URL_ENV, plan.FORGEJO_TOKEN_ENV)
    env = edge_machine.sandbox.env
    garage = edge_machine.sandbox.home / ".config" / "agent-tools" / "garage.env"
    garage.write_text("".join(f"{name}={env[name]}\n" for name in names), encoding="utf-8")
    garage.chmod(0o600)
    shell = {key: value for key, value in env.items() if key not in names}
    base, newer = edge_machine.origin.base, edge_machine.origin.newer

    done = subprocess.run([str(edge_machine.sandbox.home / ".local" / "bin" / "cox"), "upgrade"], env=shell,
                          cwd=edge_machine.sandbox.home, capture_output=True, text=True, timeout=UPGRADE_TIMEOUT_S)

    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    # unit_env.DECLARED_BASE holds the forge's names, so the note prints them
    assert f"env: loaded {', '.join(names)} from {garage}, as the units read it" in output
    assert f"edge: upgraded {base[:12]} -> {newer[:12]}" in output
    assert env[plan.FORGEJO_TOKEN_ENV] not in output
    assert edge_machine.head() == newer


def test_a_failed_upgrade_rolls_back_past_an_additive_store_migration(edge_machine_additive):
    # The newer green commit adds one store migration that declares ADDITIVE = True, and the base commit (this tree)
    # carries the rule that opens a store newer only by additive migrations. The upgrade reads both from git, says a
    # rollback past the migration is allowed, and a required doctor failure then rolls it back.
    machine = edge_machine_additive
    provider = machine.sandbox.home / ".config" / "agent-tools" / "provider.yaml"
    provider.write_text(plan.provider_profile_text(plan.closed_port_url(machine.sandbox.store_url, _closed_port())),
                        encoding="utf-8")
    base, newer = machine.origin.base, machine.origin.newer
    added = machine.sandbox.git(machine.checkout, "diff", "--name-only", base, newer)
    assert added.startswith("src/graphs/harness/store_ddl_"), added
    number = added.removeprefix("src/graphs/harness/store_ddl_").removesuffix(".py")

    done = machine.cox("upgrade", timeout=UPGRADE_TIMEOUT_S)

    output = done.stdout + done.stderr
    assert done.returncode == 1, output
    assert (f"edge: {newer[:12]} adds additive store migrations {number}; {base[:12]} opens a store that has them, "
            "so a failed doctor can still roll back past them") in output
    assert "cannot roll back past" not in output
    assert f"edge: rolled back {newer[:12]} -> {base[:12]}" in output
    assert machine.head() == base
    assert not (machine.checkout / added).exists()
    record = _record(machine)
    assert (record["previous"], record["chosen"], record["outcome"]) == (base, newer, "rolled_back")


def _sql(url: str, statement: str, *args: object) -> list[tuple]:
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(url, connect_timeout=10, autocommit=True) as conn:
        cursor = conn.execute(statement, args)
        return cursor.fetchall() if cursor.description else []


def _host_state(url: str, host: str) -> str:
    return _sql(url, "SELECT state FROM hosts WHERE name = %s", host)[0][0]


def test_the_host_is_draining_when_the_units_restart_and_active_after_and_a_live_claim_is_waited_for(edge_machine):
    machine = edge_machine
    sandbox, url, host = machine.sandbox, machine.sandbox.store_url, socket.gethostname()
    unit_dir = sandbox.home / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / "coxswain-lander.service").write_text(LANDER_UNIT, encoding="utf-8")
    log = sandbox.home / "systemctl.log"
    shim = sandbox.home / ".local" / "bin" / "systemctl"
    shim.write_text(SYSTEMCTL.format(python=sys.executable, url=url, host=host, log=str(log)), encoding="utf-8")
    shim.chmod(0o755)
    added = sandbox.harness("harness.store_cli", "host", "upsert", host, "--ssh", host, "--capacity", "1", "--by", "smoke",
                            "--store-url", url)
    assert added.returncode == 0, added.stdout + added.stderr
    assert _host_state(url, host) == "active"
    # A lane live on this host, as a worker's run holds it: an unexpired lease and a run row naming the host.
    now = datetime.now(UTC).isoformat()
    _sql(url, "INSERT INTO leases (name, holder, epoch, heartbeat_at, expires_at) VALUES ('runs:claim', 'smoke', 1, %s, "
              "'9999-12-31T00:00:00+00:00')", now)
    _sql(url, "INSERT INTO runs (run_id, launched_at, started_at, status, host) VALUES ('claim-1', %s, %s, 'running', %s)",
         now, now, host)
    base, newer = machine.origin.base, machine.origin.newer

    upgrade = subprocess.Popen([str(sandbox.home / ".local" / "bin" / "cox"), "upgrade"], env=sandbox.env, cwd=sandbox.home,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + UPGRADE_TIMEOUT_S
        while _host_state(url, host) != "draining":
            assert upgrade.poll() is None and time.monotonic() < deadline, "the upgrade never drained the host: " + (
                upgrade.stdout.read() if upgrade.poll() is not None else "still running")
            time.sleep(1)
        time.sleep(DRAIN_POLL_S + 2)  # a poll has passed with the claim live: nothing may have moved or restarted
        assert upgrade.poll() is None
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
    assert log.read_text(encoding="utf-8").splitlines() == ["restart draining"]
    assert _host_state(url, host) == "active"
    assert f"edge: host {host} is active again" in output
