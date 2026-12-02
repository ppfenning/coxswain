from __future__ import annotations

import datetime
import json

from agent_tools import host_cmd

NOW = datetime.datetime(2026, 12, 2, 12, 0, tzinfo=datetime.UTC)
HELD = "a" * 40


def _row(on_disk: str | None, **extra: object) -> dict:
    versions = {"login_ok": True, **extra}
    if on_disk is not None:
        versions["cartridge_snapshot"] = {"fetched": on_disk, "on_disk": on_disk}
    return {"name": "host-a", "ssh": "host-a", "capacity": 2, "state": "active",
            "beat_at": "2026-12-02T11:58:00+00:00", "versions_json": json.dumps(versions)}


def test_a_row_with_no_record_shows_none_recorded():
    row = _row(None)
    assert host_cmd.snapshot_label(row) == "none recorded"
    assert "cartridges none recorded" in host_cmd.host_line(row, NOW)


def test_the_host_line_shows_the_short_sha_held():
    assert host_cmd.host_line(_row(HELD), NOW).endswith(f"cartridges {HELD[:12]}")
