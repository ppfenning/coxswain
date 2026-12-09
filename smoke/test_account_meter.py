"""Two provider accounts each keep their own usage figure, and `cox usage assess --account` reads each back.

Each account's status-line file sits beside the default one as `rate-limits.<provider>.<label>.json` in the
sandbox's state directory, the file `usage_meter.meter_path` names and the chair's publisher reads. The real
installed `cox` assesses `claude:a` and then `claude:b`; each answer must carry its own weekly percentage.
"""

import datetime
import json

STATE_DIR = (".local", "state", "coxswain")  # usage_meter.STATE_DIR under the sandbox's HOME


def _write_reading(sandbox, label, weekly_used):
    now = datetime.datetime.now(datetime.UTC)
    doc = {
        "five_hour": {"used_percentage": 1.0, "resets_at": int((now + datetime.timedelta(hours=4)).timestamp())},
        "seven_day": {"used_percentage": weekly_used, "resets_at": int((now + datetime.timedelta(days=3)).timestamp())},
        "observed_at": now.isoformat(),
    }
    state = sandbox.home.joinpath(*STATE_DIR)
    state.mkdir(parents=True, exist_ok=True)
    (state / f"rate-limits.claude.{label}.json").write_text(json.dumps(doc), encoding="utf-8")


def _assess(sandbox, account):
    done = sandbox.cox("usage", "assess", "--json", "--account", account, "--runs-dir", str(sandbox.workspace / "runs"), timeout=120)
    assert "Traceback" not in done.stderr, done.stderr
    assert done.stdout.startswith("{"), (done.returncode, done.stdout[-800:], done.stderr[-800:])
    return json.loads(done.stdout)


def test_each_account_is_assessed_against_its_own_figure(sandbox):
    _write_reading(sandbox, "a", 12.0)
    _write_reading(sandbox, "b", 91.0)
    first, second = _assess(sandbox, "claude:a"), _assess(sandbox, "claude:b")
    assert first != second, (first, second)
    assert "weekly 12%" in first["reason"], first
    assert "weekly 91%" in second["reason"], second
