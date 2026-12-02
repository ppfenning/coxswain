from __future__ import annotations

import datetime
import json

from agent_tools import host_cmd

NOW = datetime.datetime(2026, 12, 2, 12, 0, tzinfo=datetime.UTC)
NEW = "a" * 40
OLD = "b" * 40


def _row(on_disk: str | None, **extra: object) -> dict:
    versions = {"login_ok": True, **extra}
    if on_disk is not None:
        versions["cartridge_snapshot"] = {"fetched": on_disk, "on_disk": on_disk}
    return {"name": "host-a", "ssh": "host-a", "capacity": 2, "state": "active",
            "beat_at": "2026-12-02T11:58:00+00:00", "versions_json": json.dumps(versions)}


def test_a_row_holding_the_latest_snapshot_gets_no_warning():
    assert host_cmd.snapshot_drift_row(_row(NEW), NEW) is None


def test_a_stale_row_gets_a_warning_naming_both_short_shas():
    warning = host_cmd.snapshot_drift_row(_row(OLD), NEW)
    assert warning is not None and OLD[:12] in warning and NEW[:12] in warning and OLD[:13] not in warning


def test_a_row_with_no_record_shows_none_recorded_and_no_warning():
    row = _row(None)
    assert host_cmd.snapshot_label(row) == "none recorded"
    assert "cartridges none recorded" in host_cmd.host_line(row, NOW)
    assert host_cmd.snapshot_drift_row(row, NEW) is None


def test_an_unknown_latest_gives_no_warning():
    assert host_cmd.snapshot_drift_row(_row(OLD), None) is None


def test_the_host_line_shows_the_short_sha_held():
    assert host_cmd.host_line(_row(NEW), NOW).endswith(f"cartridges {NEW[:12]}")


def test_the_doctor_line_carries_the_warning_and_a_matching_row_is_unchanged():
    stale = host_cmd.doctor_line(_row(OLD), NOW, NEW)
    assert stale.splitlines()[-1] == host_cmd.snapshot_drift_row(_row(OLD), NEW)
    assert host_cmd.doctor_line(_row(NEW), NOW, NEW) == host_cmd.doctor_line(_row(NEW), NOW)
    assert host_cmd.doctor_line(_row(OLD), NOW) == host_cmd.doctor_line(_row(OLD), NOW, None)
