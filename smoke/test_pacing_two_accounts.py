"""`cox chair status` and `cox worker status` show each account's figure and stop, one account at its stop.

Two accounts publish their own meter row to the store through the chair's recorder, and `runs/policy.pacing.json`
holds one stop per account. `claude:b` is past its stop and `claude:a` is under it. The real installed `cox` prints a
line per account: the stopped one is named STOPPED and the other is open, so the lanes on `claude:a` keep claiming.
The account names are placeholders.
"""

from smoke.test_account_meter import _publish, _write_pacing


def _account_lines(out: str) -> dict[str, str]:
    return {ln.removeprefix("account ").split(": ")[0]: ln for ln in out.splitlines() if ln.startswith("account ")}


def _two_accounts(sandbox) -> None:
    _write_pacing(sandbox)
    _publish(sandbox, "claude:a", 12.0)
    _publish(sandbox, "claude:b", 91.0)


def test_chair_status_shows_each_accounts_figure_and_stop_and_names_the_stopped_one(sandbox):
    _two_accounts(sandbox)
    done = sandbox.cox("chair", "status")
    assert "Traceback" not in done.stderr, done.stderr
    lines = _account_lines(done.stdout)
    assert lines["claude:a"] == "account claude:a: figure 12, stop 60 weekly_percent, open", done.stdout
    assert lines["claude:b"] == "account claude:b: figure 91, stop 60 weekly_percent, STOPPED", done.stdout


def test_worker_status_shows_each_accounts_figure_and_stop_and_names_the_stopped_one(sandbox):
    _two_accounts(sandbox)
    done = sandbox.cox("worker", "status", cwd=sandbox.workspace)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = _account_lines(done.stdout)
    assert lines["claude:a"] == "account claude:a: figure 12, stop 60 weekly_percent, open", done.stdout
    assert lines["claude:b"] == "account claude:b: figure 91, stop 60 weekly_percent, STOPPED", done.stdout
