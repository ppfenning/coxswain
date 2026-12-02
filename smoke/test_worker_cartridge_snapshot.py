"""`cox host list` shows the cartridge snapshot a worker holds and `cox host doctor` warns when it is not the chair's latest.

A real installed `cox` against the test's store. The chair publishes a snapshot. This machine's worker directory holds
older files, and `cox host beat` records them. The doctor must warn and name both short shas. A fetch with --replace
over the stale directory and a second beat must clear the warning and put the new short sha on the list line.
"""

import socket

import pytest

pytest.importorskip("psycopg")


def _beat(sandbox) -> None:
    done = sandbox.cox("host", "beat")
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_stale_worker_is_warned_by_the_doctor_until_it_fetches(sandbox):
    name = socket.gethostname()
    held = sandbox.workspace / "cartridges"
    chair = sandbox.home / "chair-cartridges"
    sandbox.write("cartridges/team/cartridge.yaml", "k: old\n")
    (chair / "team").mkdir(parents=True)
    (chair / "team" / "cartridge.yaml").write_text("k: new\n", encoding="utf-8")

    published = sandbox.cox("route", "cartridges", "publish", "--into", str(chair))
    assert published.returncode == 0, published.stdout + published.stderr
    new = published.stdout.strip().splitlines()[-1]
    added = sandbox.cox("host", "add", name, "--ssh", "host-a.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr

    _beat(sandbox)
    stale = sandbox.cox("host", "doctor", name, timeout=300).stdout
    warning = next((line for line in stale.splitlines() if line.startswith("cartridge snapshot: stale")), "")
    assert new[:12] in warning and "chair latest" in warning and "on disk" in warning, stale

    fetched = sandbox.cox("route", "cartridges", "fetch", "--sha", new, "--replace", "--into", str(held))
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    _beat(sandbox)
    fresh = sandbox.cox("host", "doctor", name, timeout=300).stdout
    assert "cartridge snapshot: stale" not in fresh, fresh
    listed = sandbox.cox("host", "list")
    line = next(row for row in listed.stdout.splitlines() if row.startswith(name))
    assert line.endswith(f"cartridges {new[:12]}"), listed.stdout
