"""`cox host list` shows the cartridge snapshot a worker holds.

A real installed `cox` against the test's store. The chair publishes a snapshot. This machine's worker directory is
fetched to it with --replace and `cox host beat` records it. The list line must end with the new short sha. The drift
warning is `cox setup doctor`'s `lane host cartridges` row, covered by smoke/test_cartridge_snapshot_visibility.py.
"""

import socket

import pytest

pytest.importorskip("psycopg")


def test_a_fetched_snapshot_is_shown_on_the_host_list_line(sandbox):
    name = socket.gethostname()
    held = sandbox.workspace / "cartridges"
    chair = sandbox.home / "chair-cartridges"
    (chair / "team").mkdir(parents=True)
    (chair / "team" / "cartridge.yaml").write_text("k: new\n", encoding="utf-8")

    published = sandbox.cox("route", "cartridges", "publish", "--into", str(chair))
    assert published.returncode == 0, published.stdout + published.stderr
    new = published.stdout.strip().splitlines()[-1]
    added = sandbox.cox("host", "add", name, "--ssh", "host-a.invalid", "--capacity", "1")
    assert added.returncode == 0, added.stdout + added.stderr

    fetched = sandbox.cox("route", "cartridges", "fetch", "--sha", new, "--replace", "--into", str(held))
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    beat = sandbox.cox("host", "beat")
    assert beat.returncode == 0, beat.stdout + beat.stderr
    listed = sandbox.cox("host", "list")
    line = next(row for row in listed.stdout.splitlines() if row.startswith(name))
    assert line.endswith(f"cartridges {new[:12]}"), listed.stdout
