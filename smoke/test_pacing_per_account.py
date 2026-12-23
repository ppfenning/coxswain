"""Pacing is per provider account: two accounts, `host-a` on `claude:a` and `host-b` on `claude:b`, the first past its stop.

`runs/policy.pacing.json` names both accounts with a stop of 60 percent, and each account publishes its own meter row
to the store: `claude:a` at 91, `claude:b` at 12. The installed interpreter builds the chair's own wiring
(`cli._chair_run_deps`) over the real store and the profile's two lane hosts, gathers the real facts, and plans the free
lanes with `chair_plan_fill.host_free_slots`: `host-a` has none and `host-b` has room. The same facts formatted by
`chair_report.format_status` name each account's figure and stop on the chair line.

Two real `cox worker once` processes, one per account, then share the store. The worker on the stopped account makes no
claim and the worker on the open account claims the queued phase. The real installed `cox chair status` and
`cox worker status` each print both accounts' lines. The host and account names are placeholders.
"""

from smoke.test_account_meter import _publish, _write_pacing
from smoke.test_pacing_two_accounts import _account_lines, _on_account
from smoke.test_worker_claims import INITIATIVE, Worker, _queued, _row

PLAN = """import datetime, json, os, socket
from pathlib import Path
from agent_tools import chair_plan_fill, chair_report, cli, route

profile_path = Path.home() / ".config" / "agent-tools" / "profile.yaml"
profile = route.parse_profile(profile_path.read_text())
runs_dir = Path(profile["workspace_dir"]) / "runs"
deps = cli._chair_run_deps(runs_dir, profile, "smoke", os.getpid(), socket.gethostname(), True, lambda line: None,
                           profile_path, "store")
now = datetime.datetime.now(datetime.UTC)
facts = deps.gather(deps.facts_deps, now)
slots = {{name: free for name, _weight, _caps, free, _assigned in chair_plan_fill.host_free_slots(facts)}}
print(json.dumps({{"free": slots, "line": chair_report.format_status(facts, [], [], now)}}))
"""


def _two_accounts(sandbox) -> None:
    """The policy naming `claude:a` and `claude:b`, the first at 91 of its stop of 60 and the second at 12."""
    _write_pacing(sandbox)
    _publish(sandbox, "claude:a", 91.0)
    _publish(sandbox, "claude:b", 12.0)


def _lane_hosts(sandbox) -> None:
    """`host-a` on `claude:a` and `host-b` on `claude:b`, as table rows and in the profile that names their accounts."""
    blocks = ""
    for name, account in (("host-a", "claude:a"), ("host-b", "claude:b")):
        added = sandbox.cox("host", "add", name, "--ssh", f"{name}.invalid", "--capacity", "2")
        assert added.returncode == 0, added.stdout + added.stderr
        blocks += f"  - name: {name}\n    ssh: {name}.invalid\n    workspace_dir: {sandbox.workspace}\n    account: {account}\n"
    path = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    path.write_text(path.read_text(encoding="utf-8") + f"lane_hosts:\n{blocks}", encoding="utf-8")


def test_the_chair_plan_gives_lanes_only_to_the_host_on_the_open_account_and_the_line_names_both_accounts(sandbox):
    _two_accounts(sandbox)
    _lane_hosts(sandbox)
    planned = sandbox.python_json(PLAN.format())
    assert planned["free"]["host-a"] == 0, planned
    assert planned["free"]["host-b"] > 0, planned
    assert "claude:a 91% of 60% STOPPED, claude:b 12% of 60%" in planned["line"], planned["line"]


def test_the_worker_on_the_stopped_account_makes_no_claim_and_the_worker_on_the_open_account_claims(launchable, repo):
    sandbox = launchable.sandbox
    queued = _queued(launchable, sandbox)
    assert (queued["state"], queued["claim_epoch"], queued["attempts"]) == ("ready", 0, 0), queued
    _two_accounts(sandbox)

    stopped = Worker(_on_account(sandbox, "claude:a"), "once", "--name", "host-a").finished()
    assert "host-a stops claiming, its account is at its stop" in stopped, stopped
    assert f"claimed {INITIATIVE}/p1" not in stopped, stopped
    row = _row(sandbox)
    assert (row["state"], row["claim_epoch"], row["attempts"]) == ("ready", 0, 0), (row, stopped)

    opened = Worker(_on_account(sandbox, "claude:b"), "once", "--name", "host-b").finished()
    assert f"host-b claimed {INITIATIVE}/p1" in opened, opened
    row = _row(sandbox)
    assert (row["state"], row["outcome"], row["claim_epoch"], row["updated_by"]) == ("finished", "approved", 1, "host-b"), (row, opened)


def test_both_status_commands_print_both_accounts_and_mark_the_stopped_one(sandbox):
    _two_accounts(sandbox)
    for args in (("chair", "status"), ("worker", "status")):
        done = sandbox.cox(*args, cwd=sandbox.workspace)
        assert "Traceback" not in done.stderr, done.stderr
        lines = _account_lines(done.stdout)
        assert lines["claude:a"] == "account claude:a: figure 91, stop 60 weekly_percent, STOPPED", (args, done.stdout)
        assert lines["claude:b"] == "account claude:b: figure 12, stop 60 weekly_percent, open", (args, done.stdout)
