"""`cox host beat` stores a capacity record beside host_facts and host_load in the host row's versions_json."""

import json
import socket

FIELDS = {"cores", "free_mem_mb", "load_avg", "lanes_busy", "lanes_free"}


def _row(sandbox, name: str) -> dict:
    done = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "host", "list")
    assert done.returncode == 0, done.stderr
    return next(row for row in json.loads(done.stdout) if row["name"] == name)


def test_a_host_beat_leaves_a_capacity_record_on_the_host_row(sandbox):
    name = socket.gethostname()
    added = sandbox.cox("host", "add", name, "--ssh", "beat-host.invalid", "--capacity", "2")
    assert added.returncode == 0, added.stdout + added.stderr
    beat = sandbox.cox("host", "beat", name)
    assert beat.returncode == 0, beat.stdout + beat.stderr
    versions = _row(sandbox, name)["versions_json"]
    capacity = versions["capacity"]
    assert set(capacity) == FIELDS
    assert (capacity["lanes_busy"], capacity["lanes_free"]) == (0, 2)
    assert {"host_facts", "host_load"} <= set(versions)
