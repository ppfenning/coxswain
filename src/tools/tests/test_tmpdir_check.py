"""The doctor's `lane TMPDIR` rows, judged over mount tables in /proc/self/mountinfo's own format."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from agent_tools import tmpdir_check
from agent_tools.tmpdir_check import UnitTmpdir
from harness.extras_tests import linux_only

# A host like the E1 one: / on ext4, /tmp a tmpfs with user quotas, /var/tmp on the root disk, a big quota'd /srv.
MOUNTINFO = """\
22 1 259:2 / / rw,relatime shared:1 - ext4 /dev/nvme0n1p2 rw
30 22 0:27 / /tmp rw,nosuid,nodev shared:5 - tmpfs tmpfs rw,size=8G,inode64,usrquota,usrquota_block_hardlimit=1073741824
31 22 259:3 / /srv rw,relatime shared:6 - xfs /dev/nvme0n1p3 rw,usrquota
32 22 259:4 / /data rw,relatime shared:7 - ext4 /dev/sdb1 rw,usrjquota=aquota.user,jqfmt=vfsv1
33 22 0:28 / /mnt/with\\040space rw shared:8 - tmpfs tmpfs rw
garbage line
"""
MOUNTS = tmpdir_check.parse_mountinfo(MOUNTINFO)
DEFAULT = "/var/tmp/coxswain-alice"


def _row(tmpdir: str, source: str | None = "unit", unit: str = "coxswain-lander.service") -> dict:
    [row] = tmpdir_check.rows([UnitTmpdir(unit, tmpdir, tmpdir, source)], MOUNTS, DEFAULT)
    return row


def test_the_mount_table_is_read_with_both_option_sets_and_escaped_points():
    assert [m.point for m in MOUNTS] == ["/", "/tmp", "/srv", "/data", "/mnt/with space"]
    assert MOUNTS[1].fstype == "tmpfs" and "usrquota" in MOUNTS[1].options and "nosuid" in MOUNTS[1].options
    assert tmpdir_check.mount_of("/var/tmp/coxswain-alice", MOUNTS).point == "/"
    assert tmpdir_check.mount_of("/tmp/x/y", MOUNTS).point == "/tmp"
    assert tmpdir_check.mount_of("/tmpfoo", MOUNTS).point == "/"
    assert tmpdir_check.quota_limit(MOUNTS[1].options) == 1024**3


def test_a_unit_with_no_tmpdir_on_a_quotad_tmpfs_warns_with_the_unit_and_the_upgrade_fix():
    row = _row("/tmp", source=None)
    assert row["ok"] and row["warn"] and row["check"] == "lane TMPDIR"
    assert row["detail"].startswith("coxswain-lander.service: /tmp is on /tmp (tmpfs, user quota 1.0 GB), which is RAM")
    assert f"fix: run `cox upgrade`, which sets TMPDIR={DEFAULT} in the unit" in row["detail"]


def test_any_tmpfs_warns_even_without_a_quota():
    row = _row("/mnt/with space/x", source="tmpdir.conf")
    assert row.get("warn") and "(tmpfs), which is RAM" in row["detail"]
    assert "fix: change or remove the drop-in tmpdir.conf" in row["detail"]


def test_a_disk_quota_under_the_floor_warns_and_one_whose_limit_is_unknown_says_how_to_check():
    small = tmpdir_check.parse_mountinfo("40 1 8:1 / /q rw - ext4 /dev/sdc1 rw,usrquota_block_hardlimit=5G\n")
    [row] = tmpdir_check.rows([UnitTmpdir("coxswain-chair.service", "/q/t", "/q/t", "unit")], small, DEFAULT)
    assert row.get("warn") and "user quota of 5.0 GB, under 20.0 GB" in row["detail"]
    assert "fix: set lane_tmpdir in the profile to a directory on disk" in row["detail"]
    assert "`quota -s`" in _row("/srv/scratch")["detail"] and "`quota -s`" in _row("/data/t")["detail"]


def test_an_on_disk_tmpdir_passes_and_names_where_it_came_from():
    assert _row(DEFAULT) == {"check": "lane TMPDIR", "ok": True,
                             "detail": f"coxswain-lander.service: {DEFAULT} (TMPDIR from unit)"}
    big = tmpdir_check.parse_mountinfo("40 1 8:1 / /q rw - ext4 /dev/sdc1 rw,usrquota_block_hardlimit=50G\n")
    [row] = tmpdir_check.rows([UnitTmpdir("u", "/q/t", "/q/t", None)], big, DEFAULT)
    assert "warn" not in row


def test_the_resolved_path_is_judged_so_a_symlink_into_tmp_is_caught():
    [row] = tmpdir_check.rows([UnitTmpdir("u", "/var/tmp/link", "/tmp/real", "unit")], MOUNTS, DEFAULT)
    assert row.get("warn") and "/var/tmp/link is on /tmp (tmpfs" in row["detail"]


def test_no_unit_or_no_mount_table_gives_one_passing_row():
    assert tmpdir_check.rows([], MOUNTS, DEFAULT) == [{"check": "lane TMPDIR", "ok": True, "detail": "no unit installed"}]
    [row] = tmpdir_check.rows([UnitTmpdir("u", "/tmp", "/tmp", None)], None, DEFAULT)
    assert row["ok"] and "warn" not in row and row["detail"].startswith("not checked")


def test_the_doctor_reads_each_installed_unit_and_its_drop_in_against_this_machines_mount_table(tmp_path, monkeypatch):
    """The edge over real files and this machine's /proc/self/mountinfo: the drop-in's TMPDIR is the one judged."""
    from agent_tools import cli_doctor

    monkeypatch.setenv("HOME", str(tmp_path))
    units = tmp_path / ".config/systemd/user"
    (units / "coxswain-lander.service.d").mkdir(parents=True)
    (units / "coxswain-lander.service").write_text("[Service]\nExecStart=/c lander run\n")
    (units / "coxswain-lander.service.d/tmpdir.conf").write_text(f"[Service]\nEnvironment=TMPDIR={tmp_path}\n")
    # This machine's own units are never asked what they run with: the test's units are not running.
    [row] = cli_doctor._doctor_tmpdir_rows({}, running=lambda _unit: None)
    assert row["check"] == "lane TMPDIR" and row["ok"]
    assert row["detail"].startswith("not checked") or (
        row["detail"].startswith(f"coxswain-lander.service: {tmp_path}") and "tmpdir.conf" in row["detail"])


def test_each_queue_instance_reads_its_templates_drop_ins_and_then_its_own(tmp_path, monkeypatch):
    from agent_tools import cli_doctor

    monkeypatch.setenv("HOME", str(tmp_path))
    units = tmp_path / ".config/systemd/user"
    for d in ("coxswain-chair@.service.d", "coxswain-chair@launch.service.d"):
        (units / d).mkdir(parents=True)
    (units / "coxswain-chair@.service").write_text("[Service]\nExecStart=/c chair worker --kind %i\n")
    (units / "coxswain-chair@.service.d/tmpdir.conf").write_text("[Service]\nEnvironment=TMPDIR=/var/tmp/all\n")
    (units / "coxswain-chair@launch.service.d/tmpdir.conf").write_text("[Service]\nEnvironment=TMPDIR=/var/tmp/one\n")
    found = {name: drop_ins for name, _text, drop_ins in cli_doctor._doctor_tmpdir_units(tmp_path)}
    assert set(found) == {f"coxswain-chair@{k}.service" for k in ("housekeeping", "watch", "quarantine", "decompose", "launch")}
    assert found["coxswain-chair@launch.service"] == [("tmpdir.conf", "[Service]\nEnvironment=TMPDIR=/var/tmp/one\n")]
    assert found["coxswain-chair@watch.service"] == [("tmpdir.conf", "[Service]\nEnvironment=TMPDIR=/var/tmp/all\n")]


def test_the_lander_launchd_agent_is_one_of_the_units_doctor_checks(tmp_path):
    from agent_tools import cli_doctor, lander_cli

    plist = lander_cli.plist_path(tmp_path)
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    found = {name: (text, drop_ins) for name, text, drop_ins in cli_doctor._doctor_tmpdir_units(tmp_path)}
    assert found == {"coxswain-lander.plist": ("<plist/>", [])}


def test_a_running_process_started_with_another_tmpdir_warns_until_it_restarts():
    [row] = tmpdir_check.rows([UnitTmpdir("coxswain-lander.service", DEFAULT, DEFAULT, "unit", running="/tmp")],
                              MOUNTS, DEFAULT)
    assert row.get("warn") and "the running process has TMPDIR /tmp: the unit's takes effect on its next restart" in (
        row["detail"])
    assert row["detail"].endswith("fix: `systemctl --user restart coxswain-lander.service`")
    [same] = tmpdir_check.rows([UnitTmpdir("u", DEFAULT, DEFAULT, "unit", running=DEFAULT)], MOUNTS, DEFAULT)
    assert "warn" not in same


def test_an_environ_blob_gives_its_tmpdir_or_tmp_without_one():
    assert tmpdir_check.environ_tmpdir(b"A=1\0TMPDIR=/var/tmp/x\0B=2\0") == "/var/tmp/x"
    assert tmpdir_check.environ_tmpdir(b"A=1\0") == "/tmp"


@linux_only
def test_a_processs_environ_gives_its_tmpdir_and_tmp_without_one(tmp_path):
    known = str(tmp_path / "scratch")
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; print('up', flush=True); time.sleep(5)"],
        env={**os.environ, "TMPDIR": known}, stdout=subprocess.PIPE, text=True,
    )
    try:
        # Until the child has exec'd, /proc/<pid>/environ is still the parent's; its first line means it has.
        assert child.stdout is not None and child.stdout.readline().strip() == "up"
        raw = Path(f"/proc/{child.pid}/environ").read_bytes()
        assert tmpdir_check.environ_tmpdir(raw) == known
    finally:
        child.terminate()
        child.wait()


def test_a_refused_lane_tmpdir_is_a_warning_row_before_the_units():
    out = tmpdir_check.rows([], MOUNTS, DEFAULT, refused="lane_tmpdir 'x' is not an absolute path")
    assert out[0] == {"check": "lane TMPDIR", "ok": True, "warn": True,
                      "detail": "lane_tmpdir 'x' is not an absolute path; fix the profile, then run `cox upgrade`"}
    assert len(out) == 2


def test_a_unit_that_is_not_running_has_no_running_tmpdir():
    from agent_tools import cli_doctor

    assert cli_doctor._running_tmpdir("coxswain-no-such-unit.service") is None
    assert cli_doctor._running_tmpdir("coxswain-chair.plist") is None
