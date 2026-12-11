"""Edge: check a lane host's claude login, then record the result with `cox host beat`.

Reuses `remote_argv.ssh_argv`/`token_status_argv` for the ssh invocation. The runner returns an
`ArgvResult`-shaped reply and the token verb's reply is parsed from its stdout only: the wrong belief was that
mixed stdout and stderr parse as JSON, so one stderr line made a logged-in host read as unreadable. Reuses
`host_cmd.beat_argv` for the store_cli write, so the write goes through the one path (`cox host beat`, an
injected runner) that already knows how to reach store_cli.
This module never logs a host in. It does check the loop's own machine: the wrong belief was that every
host row is reached over ssh, but the local host runs no sshd, so ssh to it always failed and recorded a
false `login_lapsed`. A host whose name equals `socket.gethostname()` runs the token verb directly.

The host's token verb (`cox setup token status --probe`) reads the host's own token file and probes it with
one turn, so the check depends on neither shell startup files nor the caller's environment. A token never
renews. A host with no token file fails at once and blocks; a rejected token blocks on its second failure in
a row.

A host whose stored versions carry the `proxy` record a beat writes (`host_cmd.with_proxy`) holds no login of its
own: the proxy holds it. Its check reads that record instead of the token verb, so a proxy the last beat saw down
keeps the host's claims held, and a host with no token file is not blocked while its proxy answers.

A host running a `runner` other than `claude-code` has no `claude` CLI to ask, so its readiness check
reads `env_names` (a provider profile's `auth_env`/`endpoint_env`) off the host instead, one `printenv`
per name, over the same local/ssh split. `claude` is never invoked on that branch.
"""
from __future__ import annotations

import json
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, cast

from agent_tools import chair_login_watch, host_cmd, lane_prereqs, store_cli
from agent_tools.remote_argv import env_check_argv, json_object_in, ssh_argv, token_status_argv

BLOCK_AFTER_FAILURES = 2
REASON_OUTPUT_CHARS = 200


class Reply(Protocol):
    """What the runner hands back for one argv: `chair_exec.ArgvResult` in production."""

    @property
    def returncode(self) -> int: ...
    @property
    def stdout(self) -> str: ...
    @property
    def mixed(self) -> str: ...


SshRun = Callable[[list[str]], Reply]
CliRun = Callable[[list[str]], dict[str, object]]


@dataclass(frozen=True)
class _Check:
    ok: bool
    expired: bool
    reason: str | None
    output: str
    unreachable: bool = False


def _remote_argv(host_name: str, ssh: str, argv: list[str]) -> list[str]:
    """`argv` unwrapped on the loop's own host (`host_name == socket.gethostname()`); `ssh_argv`-wrapped
    everywhere else."""
    return argv if host_name == socket.gethostname() else ssh_argv(ssh, argv)


def _stdout_verdict(stdout: str) -> bool | None:
    """True when stdout is JSON with `loggedIn` true; False for any other JSON object; None when stdout is
    not a JSON object."""
    status = json_object_in(stdout)
    return status.get("loggedIn") is True if status is not None else None


def _failure_reason(returncode: int, output: str) -> str:
    """The exit code and the first `REASON_OUTPUT_CHARS` characters of the trimmed output."""
    return f"exit {returncode}: {output.strip()[:REASON_OUTPUT_CHARS]}"


def _failure_count(versions: Mapping[str, object], key: str = "login_failures") -> int:
    """The stored count under `key` (`login_failures` by default); 0 when absent or not a positive int."""
    stored = versions.get(key)
    return stored if isinstance(stored, int) and not isinstance(stored, bool) and stored > 0 else 0


def _unreachable_login(count: int, now: str, reason: str | None) -> dict[str, object]:
    """The `--login-json` payload of an unreachable check. `unreachable_since` joins it once `count`
    reaches `UNREACHABLE_AFTER`. `login_ok`, `login_failures` and `beat_at` are never in it."""
    base: dict[str, object] = {chair_login_watch.UNREACHABLE_FAILURES_KEY: count, "login_checked_at": now, "reason": reason}
    return base if count < chair_login_watch.UNREACHABLE_AFTER else {**base, chair_login_watch.UNREACHABLE_SINCE_KEY: now}


def _claude_check(host_name: str, ssh: str, ssh_run: SshRun) -> _Check:
    """The host's token verb once. `loggedIn` true passes. `tokenFile` false fails with `expired` set, so the
    host blocks at once. Any other readable reply fails and counts. An unreadable reply fails with the exit
    code and output, and is unreachable when `is_unreachable_reply` says so."""
    # the probe costs one haiku turn per check
    reply = ssh_run(_remote_argv(host_name, ssh, token_status_argv(probe=True)))
    status = json_object_in(reply.stdout)
    if status is None:
        unreachable = chair_login_watch.is_unreachable_reply(reply.returncode, reply.mixed)
        return _Check(False, False, _failure_reason(reply.returncode, reply.mixed), reply.mixed, unreachable)
    if status.get("loggedIn") is True:
        return _Check(True, False, None, reply.mixed)
    stated = status.get("reason")
    reason = stated if isinstance(stated, str) and stated else _failure_reason(reply.returncode, reply.mixed)
    return _Check(False, status.get("tokenFile") is False, reason, reply.mixed)


def _stored_proxy(versions: Mapping[str, object]) -> Mapping[str, object] | None:
    """The `proxy` record the last beat stored in `versions`, or None when it stored none."""
    record = versions.get("proxy")
    return cast("Mapping[str, object]", record) if isinstance(record, Mapping) else None


def fresh_proxy_record(stdout: str) -> dict[str, object] | None:
    """The record `cox proxy probe` printed, or None when it printed none or the host named no usable proxy.

    A `configured: false` record is dropped: the host's login shell may not hold COX_PROXY_TOKEN the beat holds, and
    a missing variable over ssh must not block a host whose beat found the proxy."""
    record = json_object_in(stdout)
    if record is None or "reachable" not in record or record.get("configured") is False:
        return None
    return record


def _proxy_check(record: Mapping[str, object], host_name: str, ssh: str, ssh_run: SshRun) -> _Check:
    """A passing check when the proxy is reachable and enrolled; otherwise a failure that blocks at once with the
    reason (`proxy unreachable`, `proxy not enrolled`, `proxy half-configured`).

    The host is asked now, with `cox proxy probe` run where its beat runs (`fresh_proxy_record`), so a proxy that died
    since the last beat holds the host on this pass. The stored beat record is the answer only when that probe cannot
    be read. What remains is the interval between two chair checks: a proxy that dies inside it reads as up until the
    next one. An ssh failure is an unreachable check, as for the token verb."""
    reply = ssh_run(_remote_argv(host_name, ssh, ["cox", "proxy", "probe"]))
    if chair_login_watch.is_unreachable_reply(reply.returncode, reply.mixed):
        return _Check(False, False, _failure_reason(reply.returncode, reply.mixed), reply.mixed, True)
    ok, reason = host_cmd.proxy_login_status(fresh_proxy_record(reply.stdout) or record)
    return _Check(ok, not ok, reason or None, "")


def probe_login(host_name: str, ssh: str, ssh_run: Callable[[list[str]], tuple[int, str]]) -> bool | None:
    """True when the token verb's output says logged in; False when it says explicitly it is not; None
    when the reply cannot be read at all. Takes a `(exit code, text)` runner and never renews. The verb runs
    without `--probe`, so it spends no turn: the dashboard calls this on every feed gather, and only
    `_claude_check` pays for a probe."""
    return _stdout_verdict(ssh_run(_remote_argv(host_name, ssh, token_status_argv()))[1])


def _env_check(host_name: str, ssh: str, ssh_run: SshRun, env_names: tuple[str, ...]) -> _Check:
    """A passing check when every name in `env_names` is present; a failing one naming the first missing
    one, `"missing <name>"`, otherwise. An unreachable reply (see `is_unreachable_reply`) fails as
    `unreachable` with the usual `_failure_reason`. Fails with a fixed reason when `env_names` is empty: a
    provider profile naming neither `auth_env` nor `endpoint_env`. `claude` is never invoked here.

    Present means exit 0 and non-empty trimmed stdout. The wrong belief is that non-empty output alone
    proves the variable is set: an ssh failure (exit 255, "Connection refused" on stderr) must not read as
    present. `printenv` exits 1 on an unset name, so the exit code separates set from missing and from
    unreachable."""
    if not env_names:
        return _Check(False, False, "no auth_env or endpoint_env configured", "")
    for name in env_names:
        reply = ssh_run(_remote_argv(host_name, ssh, env_check_argv(name)))
        if chair_login_watch.is_unreachable_reply(reply.returncode, reply.mixed):
            return _Check(False, False, _failure_reason(reply.returncode, reply.mixed), reply.mixed, True)
        if reply.returncode != 0 or not reply.stdout.strip():
            return _Check(False, False, f"missing {name}", reply.mixed)
    return _Check(True, False, None, "")


def check_login_on_host(
    host_name: str,
    ssh: str,
    current_versions: Mapping[str, object],
    now: str,
    ssh_run: SshRun,
    cli_run: CliRun,
    *,
    runner: str = "claude-code",
    env_names: tuple[str, ...] = (),
) -> dict[str, object]:
    """Runs the readiness check, locally on the loop's own host and over ssh elsewhere, merges its
    `login_ok`, `check`, `reason` and `now` into `current_versions`, writes the merge through the reused
    `cox host beat` argv, and returns the row `cli_run` prints. `ssh_run` returns an `ArgvResult`.

    `runner == "claude-code"` (the default) asks the host's token verb (see `_claude_check`). A pass stores
    `login_ok` True and `login_failures` 0. A failure stores `reason` and adds one to `login_failures`;
    `login_ok` is False once that count reaches `BLOCK_AFTER_FAILURES` or the host has no token file, and
    None before. A failed check also stores the first https URL in its output as `login_url`; a passing
    check clears any stored one. Any other `runner` checks `env_names` instead, with no failure count;
    `claude` is never invoked on that branch. A host whose versions carry a `proxy` record skips the token verb:
    its `login_ok` and `reason` are the record's (`_proxy_check`), stored with `check` `proxy`.

    An unreachable check (either branch) touches neither `login_ok`, `login_failures` nor `reason`, and
    never beats, since `beat_at` is the last-seen time. It writes `unreachable_failures`,
    `login_checked_at` and `reason` through `cox host login`; at `UNREACHABLE_AFTER` in a row it also
    writes `unreachable_since` and sets the host `unreachable`. A reachable check beats as above and drops
    `unreachable_failures`.

    A reachable readiness check is followed by one `lane_prereqs` probe over the same local/ssh split, whose result
    the beat carries (`lane_prereqs.merge_versions`); placement skips a host that fails it.

    The wrong belief was "a probe the host did not answer means the host is unreachable": a hung Docker Desktop held
    the probe past the ssh bound, and the passing readiness check was thrown away for an unreachable streak. The
    readiness check alone judges reachability. A probe that times out, or that cannot be read, is one failing
    `lane probe` row: the host is blocked with that reason, and its login state is kept."""
    proxy = _stored_proxy(current_versions) if runner == "claude-code" else None
    if proxy is not None:
        check = _proxy_check(proxy, host_name, ssh, ssh_run)
    elif runner == "claude-code":
        check = _claude_check(host_name, ssh, ssh_run)
    else:
        check = _env_check(host_name, ssh, ssh_run, env_names)
    lane_rows = [] if check.unreachable else _lane_rows(host_name, ssh, ssh_run)
    if check.unreachable:
        count = _failure_count(current_versions, chair_login_watch.UNREACHABLE_FAILURES_KEY) + 1
        payload = _unreachable_login(count, now, check.reason)
        row = cli_run(["host", "login", host_name, "--login-json", json.dumps(payload, sort_keys=True)])
        # A login write the store refused is the answer: setting the host unreachable after it would hide the failure.
        if count < chair_login_watch.UNREACHABLE_AFTER or store_cli.STORE_ERROR in row:
            return row
        return cli_run(host_cmd.set_state_argv(host_name, chair_login_watch.UNREACHABLE_STATE, "chair"))
    streak_cleared = {k: v for k, v in current_versions.items() if k != chair_login_watch.UNREACHABLE_FAILURES_KEY}
    if runner == "claude-code":
        failures = 0 if check.ok else _failure_count(current_versions) + 1
        login_ok = True if check.ok else (False if check.expired or failures >= BLOCK_AFTER_FAILURES else None)
        login_url = None if check.ok else chair_login_watch.login_url_from_output(check.output)
        kept = {key: value for key, value in streak_cleared.items() if key != "reason"}
        merged = {
            **chair_login_watch.merge_login_versions(
                kept, login_ok, now, check="claude_auth" if proxy is None else "proxy", reason=check.reason,
                login_url=login_url,
            ),
            "login_failures": failures,
        }
    else:
        merged = chair_login_watch.merge_login_versions(
            streak_cleared, check.ok, now, check="env_vars", reason=check.reason
        )
    return cli_run(host_cmd.beat_argv(host_name, lane_prereqs.merge_versions(merged, lane_rows)))


def _lane_rows(host_name: str, ssh: str, ssh_run: SshRun) -> list[lane_prereqs.Row]:
    """The smoke gate's prerequisites on the host, one probe in the lane's login shell (`lane_prereqs`)."""
    reply = ssh_run(_remote_argv(host_name, ssh, lane_prereqs.probe_argv()))
    return lane_prereqs.reply_rows(reply.returncode, reply.mixed, remote=False)
