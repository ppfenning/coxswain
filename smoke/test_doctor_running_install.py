"""`cox setup doctor` reports where the interpreter running `cox` imports coxswain from (H1 item 3).

The smoke install is a plain (not editable) install of this tree, so the row is ok and says so. The row is advisory: it
never sets the doctor's exit code by itself (its judgement has unit tests in test_doctor_running_install.py).
"""

import json
import socket


def test_the_doctor_reports_the_running_install(sandbox):
    done = sandbox.cox("setup", "doctor", "--json", timeout=300)
    rows = {row["check"]: row for row in json.loads(done.stdout)["rows"]}
    assert rows["running install"] == {
        "check": "running install",
        "ok": True,
        "detail": f"{sandbox.install.python}: not an editable install",
    }


def test_the_doctor_reports_install_behind_main_as_ok(sandbox):
    done = sandbox.cox("setup", "doctor", "--json", timeout=300)
    rows = {row["check"]: row for row in json.loads(done.stdout)["rows"]}
    assert rows["install behind main"]["ok"] is True


def test_an_edge_install_whose_hosts_row_beat_reports_fifteen_behind_warns_without_failing(sandbox):
    profile = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + "upgrade_channel: edge\n", encoding="utf-8")
    host = socket.gethostname()
    versions = json.dumps({"checkouts": {"coxswain": {"branch": "main", "behind_main": 15}}})
    for argv in (("upsert", host, "--ssh", host, "--capacity", "1", "--by", "smoke"), ("beat", host, "--versions", versions)):
        done = sandbox.harness("harness.store_cli", "host", *argv, "--store-url", sandbox.store_url)
        assert done.returncode == 0, done.stdout + done.stderr
    rows = {row["check"]: row for row in json.loads(sandbox.cox("setup", "doctor", "--json", timeout=300).stdout)["rows"]}
    assert rows["install behind main"] == {
        "check": "install behind main", "ok": True, "warn": True,
        "detail": "15 commits behind main (threshold 10); run `cox upgrade`",
    }
