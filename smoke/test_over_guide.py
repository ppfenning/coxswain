"""A build that finishes past its guide, through `cox route launch epic` and the real Claude Code runner.

The `claude` binary is a stand-in script that answers each node by the schema it was sent and reports the build at a
cost far above the build's guide. The runner, the harness and `cox` are the installed ones. The epic must finish the
build, quarantine nothing, and tell the operator the cost, once, through `cox courier`.
"""

from __future__ import annotations

import json
import stat

import pytest

from smoke import plan
from smoke.test_harness_launch import INITIATIVE, NOTE, SUMMARY, TASK, _filed, _launched

pytest.importorskip("psycopg")

BUILD_COST_USD = 9.0
# The schema key each node's reply is chosen by; checked in this order.
SCHEMA_KEYS = ("goal_met", "satisfied", "applied", "verdict", "patch", "steps")
ANSWER_FOR = {
    "goal_met": "validate_phase", "satisfied": "validate_chunk", "applied": "work_state_arm",
    "verdict": "review_charter", "patch": "build", "steps": "plan",
}


def _stand_in_claude(launchable, answers: dict[str, object]) -> str:
    """A `claude` script that replies, by the key its `--json-schema` carries, with the canned answer for that node."""
    folder = launchable.sandbox.home / "claude-stand-in"
    folder.mkdir()
    branches = []
    for key in SCHEMA_KEYS:
        role = ANSWER_FOR[key]
        cost = BUILD_COST_USD if role == "build" else 0.01
        reply = {"type": "result", "is_error": False, "structured_output": answers[role], "total_cost_usd": cost,
                 "num_turns": 3}
        (folder / f"{key}.json").write_text(json.dumps(reply), encoding="utf-8")
        branches.append(f"*'\"{key}\"'*) cat '{folder / (key + '.json')}' ;;")
    script = folder / "claude"
    script.write_text("#!/bin/sh\ncat > /dev/null\ncase \"$*\" in\n" + "\n".join(branches) + "\nesac\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


def test_a_build_past_its_guide_finishes_quarantines_nothing_and_is_told_to_the_operator(launchable, repo):
    sandbox = launchable.sandbox
    _filed(sandbox)
    answers = plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE])
    provider = sandbox.home / ".config" / "agent-tools" / "provider.yaml"
    provider.write_text(plan.claude_provider_profile_text(sandbox.store_url, _stand_in_claude(launchable, answers)),
                        encoding="utf-8")
    log = _launched(sandbox, "ship-1")

    assert SUMMARY.format(run="ship-1") in log, log[-3000:]
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "approved"
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:{NOTE}") == "ok"

    inbox = sandbox.cox("courier", "inbox", "--label", "operator")
    assert inbox.returncode == 0, inbox.stdout + inbox.stderr
    told = [line for line in inbox.stdout.splitlines() if "over guide" in line]
    assert len(told) == 1, inbox.stdout
    assert f"coxswain://task/{TASK}" in told[0], told[0]
    # The guide in force is the build's own estimate, which overrides any `role_budget_usd`.
    assert "node 'build' cost $8.99 of guide $1.50; it finished and nothing was quarantined for cost" in told[0], told[0]
