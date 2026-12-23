"""`cox chair status` and `cox worker status` show each account's figure and stop, one account at its stop.

Two accounts publish their own meter row to the store through the chair's recorder, and `runs/policy.pacing.json`
holds one stop per account. `claude:b` is past its stop and `claude:a` is under it. The real installed `cox` prints a
line per account: the stopped one is named STOPPED and the other is open, so the lanes on `claude:a` keep claiming.
The account names are placeholders.

Two real `cox worker once` processes then share the store, each under a routing profile naming one of the accounts.
The worker on the stopped account says it stops claiming and leaves the queued phase unclaimed; the worker on the open
account claims it and runs it to approval.
"""

from dataclasses import replace

from smoke.test_account_meter import _publish, _write_pacing
from smoke.test_worker_claims import INITIATIVE, Worker, _queued, _row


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


def _on_account(sandbox, account: str):
    """The sandbox with a routing profile of its own: the default one plus an `account` line naming `account`."""
    default = sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    path = sandbox.home / f"profile-{account.replace(':', '-')}.yaml"
    path.write_text(default.read_text(encoding="utf-8") + f"account: {account}\n", encoding="utf-8")
    return replace(sandbox, env={**sandbox.env, "AGENT_TOOLS_PROFILE": str(path)})


def test_the_worker_on_the_stopped_account_declines_to_claim_and_the_worker_on_the_open_account_claims(launchable, repo):
    sandbox = launchable.sandbox
    queued = _queued(launchable, sandbox)
    assert (queued["state"], queued["claim_epoch"], queued["attempts"]) == ("ready", 0, 0), queued
    _two_accounts(sandbox)

    stopped = Worker(_on_account(sandbox, "claude:b"), "once", "--name", "wb").finished()
    assert "wb stops claiming, its account is at its stop" in stopped, stopped
    assert f"claimed {INITIATIVE}/p1" not in stopped, stopped
    row = _row(sandbox)
    assert (row["state"], row["claim_epoch"], row["attempts"]) == ("ready", 0, 0), (row, stopped)

    opened = Worker(_on_account(sandbox, "claude:a"), "once", "--name", "wa").finished()
    assert f"wa claimed {INITIATIVE}/p1" in opened, opened
    assert "stops claiming" not in opened, opened
    row = _row(sandbox)
    assert (row["state"], row["outcome"], row["claim_epoch"], row["updated_by"]) == ("finished", "approved", 1, "wa"), (row, opened)
