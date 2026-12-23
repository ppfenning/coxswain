"""Two provider accounts each keep their own usage figure, and `cox usage assess --account` reads each back.

Each host publishes its own status-line reading as a `meter` row keyed with its own account; another account's
figure is never a file on this host. The installed interpreter records one row per account through the chair's own
recorder (`chair_run.meter_action` into `chair_read_record.recorder` over `store_cli.runner`), as a chair on each
account's host would. The real installed `cox` then assesses `claude:a` and `claude:b`; each answer must carry its
own weekly percentage, read from its own store row. The file also proves the installed `cox usage assess` refuses
an account over its own stop from `runs/policy.pacing.json`, while the other account stays under its stop.
"""

import datetime
import json

PUBLISH = """import json
from pathlib import Path
from agent_tools import chair_read_record, chair_run, store_cli
runs = Path({runs!r})
record = chair_read_record.recorder(runs, lambda: 1, lambda: {ts!r}, store_cli.runner(runs), "chair")
record(chair_run.meter_action({doc!r}, {account!r}))
print(json.dumps(True))
"""


def _publish(sandbox, account, weekly_used):
    now = datetime.datetime.now(datetime.UTC)
    doc = {
        "five_hour": {"used_percentage": 1.0, "resets_at": int((now + datetime.timedelta(hours=4)).timestamp())},
        "seven_day": {"used_percentage": weekly_used, "resets_at": int((now + datetime.timedelta(days=3)).timestamp())},
        "observed_at": now.isoformat(),
    }
    runs = str(sandbox.workspace / "runs")
    assert sandbox.python_json(PUBLISH.format(runs=runs, ts=now.isoformat(), doc=doc, account=account)) is True


def _assess(sandbox, account):
    done = sandbox.cox("usage", "assess", "--json", "--account", account, "--runs-dir", str(sandbox.workspace / "runs"), timeout=120)
    assert "Traceback" not in done.stderr, done.stderr
    assert done.stdout.startswith("{"), (done.returncode, done.stdout[-800:], done.stderr[-800:])
    return json.loads(done.stdout)


def _assess_text(sandbox, account):
    done = sandbox.cox("usage", "assess", "--account", account, "--runs-dir", str(sandbox.workspace / "runs"), timeout=120)
    assert "Traceback" not in done.stderr, done.stderr
    return done


def _write_pacing(sandbox):
    runs = sandbox.workspace / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    accounts = {account: {"unit": "weekly_percent", "stop": 60} for account in ("claude:a", "claude:b")}
    (runs / "policy.pacing.json").write_text(json.dumps({"accounts": accounts}))


def test_each_account_is_assessed_against_its_own_store_row(sandbox):
    _publish(sandbox, "claude:a", 12.0)
    _publish(sandbox, "claude:b", 91.0)
    first, second = _assess(sandbox, "claude:a"), _assess(sandbox, "claude:b")
    assert first != second, (first, second)
    assert "weekly 12%" in first["reason"], first
    assert "weekly 91%" in second["reason"], second


def test_an_account_over_its_own_stop_is_refused_and_the_other_is_not(sandbox):
    _write_pacing(sandbox)
    _publish(sandbox, "claude:a", 12.0)
    _publish(sandbox, "claude:b", 91.0)
    stopped, open_ = _assess_text(sandbox, "claude:b"), _assess_text(sandbox, "claude:a")
    assert stopped.returncode == 4, (stopped.returncode, stopped.stdout[-800:], stopped.stderr[-800:])
    assert "claude:b: weekly_percent 91 of stop 60; stopped" in stopped.stdout, (stopped.stdout, stopped.stderr[-800:])
    assert open_.returncode == 0, (open_.returncode, open_.stdout[-800:], open_.stderr[-800:])
    assert "under the stop" in open_.stdout, (open_.stdout, open_.stderr[-800:])
