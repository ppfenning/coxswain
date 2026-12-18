"""A standing `needs_chair` alarm is recorded once, not again on every chair pass.

Drives the real `agent_tools.chair_read_record.recorder` with `agent_tools.store_cli.runner` against the sandbox
store through five identical passes (leaving one row with `last_seen` updated), a changed reason (adding a second row),
and a landed `land` followed by the same alarm again (adding a third row).
"""

from __future__ import annotations

import json

import pytest

psycopg = pytest.importorskip("psycopg")

RUN = """import json
from pathlib import Path
from agent_tools import chair_read_record, route, store_cli

profile = route.parse_profile((Path.home() / ".config" / "agent-tools" / "profile.yaml").read_text())
runs_dir = Path(profile["workspace_dir"]) / "runs"
stamps = iter([
    "2026-12-10T00:01:00Z",
    "2026-12-10T00:02:00Z",
    "2026-12-10T00:03:00Z",
    "2026-12-10T00:04:00Z",
    "2026-12-10T00:05:00Z",
    "2026-12-10T00:06:00Z",
    "2026-12-10T00:07:00Z",
    "2026-12-10T00:08:00Z",
])
record = chair_read_record.recorder(
    runs_dir, lambda: 1, lambda: next(stamps), store=store_cli.runner(runs_dir), holder="chair-smoke"
)
alarm = {
    "kind": "needs_chair",
    "status": "recorded",
    "initiative": "ship",
    "task_id": "t1",
    "cause": "review",
    "reason": "needs review",
}
for _ in range(5):
    record(alarm)
record({**alarm, "reason": "different reason"})
record({"kind": "land", "status": "landed", "initiative": "ship", "task_id": "t1", "reason": "merged"})
record(alarm)
print(json.dumps(True))
"""


def test_chair_standing_alarm_leaves_one_row_until_reason_changes_or_alarm_closes(sandbox):
    assert sandbox.python_json(RUN) is True
    with psycopg.connect(sandbox.store_url) as conn:
        rows = conn.execute(
            "SELECT ts, kind, reason, action_json::text FROM chair_actions WHERE target = %s ORDER BY ts ASC",
            ("t1",),
        ).fetchall()
    needs = [r for r in rows if r[1] == "needs_chair"]
    assert len(needs) == 3, rows
    assert needs[0][0] == "2026-12-10T00:01:00Z"
    assert needs[0][2] == "needs review"
    assert json.loads(needs[0][3])["last_seen"] == "2026-12-10T00:05:00Z"
    assert needs[1][2] == "different reason"
    assert needs[2][0] == "2026-12-10T00:08:00Z"
    assert needs[2][2] == "needs review"
