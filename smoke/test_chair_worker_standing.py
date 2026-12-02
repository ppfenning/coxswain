"""`cox chair status` prints the lanes of up phase workers only, from the same `workers` rows `cox worker status` reads.

An up worker with 3 lanes and a stale one with 2 are written into the store, and the real entry point is run: the
counted capacity line reads 3 and the stale worker is named with its beat age. The line is display only: no planning
path reads it. The exit code stays what the queue kinds say.
The names are placeholders.
"""

from __future__ import annotations

import re

from smoke.conftest import register_worker


def test_chair_status_prints_the_up_worker_s_lanes_as_counted_and_names_the_stale_one_with_its_beat_age(sandbox):
    clean = sandbox.cox("chair", "status")
    assert clean.returncode == 0 and "phase workers" not in clean.stdout, clean.stdout + clean.stderr

    register_worker(sandbox, "host-a", 3, 20, "machine-host-a")
    register_worker(sandbox, "host-b", 2, 120, "machine-host-b")
    done = sandbox.cox("chair", "status")
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert "phase workers:" in out and re.search(r"host-a: up, 3 lane\(s\), beat \d+s ago", out), out
    assert re.search(r"host-b: stale, 2 lane\(s\), beat 2m\d\ds ago", out), out
    (capacity,) = [ln for ln in out.splitlines() if "counted capacity" in ln]
    assert capacity.startswith("  counted capacity: 3 lane(s); left out: host-b stale (beat 2m"), capacity
