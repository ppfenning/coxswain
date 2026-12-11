import json

from lane_probe_replies import PASSING, PASSING_VERSIONS, is_lane_probe

from agent_tools import chair_login_check, host_cmd, lane_prereqs
from agent_tools.chair_exec import ArgvResult
from agent_tools.chair_login_check import check_login_on_host, fresh_proxy_record
from agent_tools.proxy_probe import half_configured_record, proxy_record
from agent_tools.remote_argv import ssh_argv, token_status_argv

NOW = "2026-09-28T00:00:00+00:00"
SSH_BOUND = ["ssh", "-o", "ConnectTimeout=30", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3"]
VERB = token_status_argv(probe=True)
LANE = lane_prereqs.probe_argv()
PROXY = ["cox", "proxy", "probe"]
TOKEN_PATH = "/home/user/.config/coxswain/claude-token"
NO_FILE_REASON = f"claude token: no token file at {TOKEN_PATH}"
REJECTED_REASON = "claude token: the probe was rejected"
LOGGED_IN = '{"loggedIn": true, "tokenFile": true}'
REJECTED = json.dumps({"loggedIn": False, "tokenFile": True, "reason": REJECTED_REASON})
NO_FILE = json.dumps({"loggedIn": False, "tokenFile": False, "reason": NO_FILE_REASON})


def _reply(code: int, stdout: str = "", stderr: str = "") -> ArgvResult:
    return ArgvResult(code, stdout, stderr, stdout + stderr)


def _versions_arg(argv: list[str]) -> dict:
    return json.loads(argv[argv.index("--versions") + 1])


def _recording_cli(captured: list, argvs: list | None = None) -> object:
    """Records a beat's `--versions` or a login-merge's `--login-json` payload in `captured`, and every
    argv in `argvs`. A set-state call is only in `argvs`."""

    def cli_run(argv: list[str]) -> dict:
        if argvs is not None:
            argvs.append(argv)
        if argv[:2] == ["host", "set-state"]:
            return {"state": argv[3]}
        flag = "--login-json" if argv[:2] == ["host", "login"] else "--versions"
        captured.append(json.loads(argv[argv.index(flag) + 1]))
        return {"versions_json": captured[-1]}

    return cli_run


def _fake(statuses: list[ArgvResult], proxy: ArgvResult | None = None):
    """A runner that answers the token verb argv from `statuses` in order, the proxy probe with `proxy` (an unreadable
    reply when None) and the lane probe with a passing reply, and records every argv. Any other argv raises."""
    calls: list = []
    queue = list(statuses)

    def run(argv: list[str]) -> ArgvResult:
        calls.append(argv)
        text = argv[-1] if argv[0] == "ssh" else " ".join(argv)
        if is_lane_probe(argv):
            return _reply(0, PASSING)
        if "cox proxy probe" in text:
            return proxy or _reply(1, "")
        if "cox setup token status --probe" in text:
            return queue.pop(0)
        raise AssertionError(f"unexpected argv {argv}")

    return run, calls


def _check(statuses, versions=None) -> tuple[dict, list]:
    run, calls = _fake(statuses)
    captured: list = []
    check_login_on_host("shed", "user@shed", versions or {}, NOW, run, _recording_cli(captured))
    return captured[0], calls


def test_a_logged_in_host_merges_login_ok_true_and_now_and_keeps_existing_keys() -> None:
    run, calls = _fake([_reply(0, LOGGED_IN)])

    def cli_run(argv: list[str]) -> dict:
        return {"name": "shed", "versions_json": _versions_arg(argv)}

    row = check_login_on_host("shed", "user@shed", {"cox": "1.2.3"}, NOW, run, cli_run)

    versions = row["versions_json"]
    assert versions["login_ok"] is True
    assert versions["login_checked_at"] == NOW
    assert versions["login_failures"] == 0
    assert versions["cox"] == "1.2.3"
    assert calls == [ssh_argv("user@shed", VERB), ssh_argv("user@shed", LANE)]


def test_a_missing_token_file_blocks_the_host_on_the_first_check_with_the_reply_reason() -> None:
    versions, calls = _check([_reply(1, NO_FILE)])

    assert versions["login_ok"] is False
    assert versions["login_failures"] == 1
    assert versions["reason"] == f"claude token: no token file at {TOKEN_PATH}"
    assert len(calls) == 2  # the token verb, then the lane probe


def test_a_stored_half_configured_proxy_record_blocks_the_host_and_never_runs_the_token_verb() -> None:
    run, calls = _fake([_reply(0, LOGGED_IN)])  # a local token that would pass, were the verb asked
    captured: list = []
    half = {"proxy": half_configured_record(), "login_ok": False, "reason": "proxy half-configured"}

    check_login_on_host("shed", "user@shed", half, NOW, run, _recording_cli(captured))

    assert (captured[0]["login_ok"], captured[0]["check"], captured[0]["reason"]) == (False, "proxy", "proxy half-configured")
    assert calls == [ssh_argv("user@shed", PROXY), ssh_argv("user@shed", LANE)]


def _proxy_check_of(stored: dict, reply: ArgvResult) -> dict:
    run, _ = _fake([], reply)
    captured: list = []
    check_login_on_host("shed", "user@shed", {"proxy": stored}, NOW, run, _recording_cli(captured))
    return captured[0]


def test_a_proxy_that_died_since_the_last_beat_holds_the_host_now() -> None:
    up = proxy_record(200, {"accounts": [{"id": "claude-a", "login_valid": True}]})
    down = _reply(0, json.dumps(proxy_record(None, None, "connection refused")))

    versions = _proxy_check_of(up, down)

    assert (versions["login_ok"], versions["check"]) == (False, "proxy")
    assert "proxy unreachable" in versions["reason"]


def test_an_unreadable_or_unconfigured_probe_leaves_the_stored_record_as_the_answer() -> None:
    up = proxy_record(200, {"accounts": [{"id": "claude-a", "login_valid": True}]})

    assert _proxy_check_of(up, _reply(1, ""))["login_ok"] is True
    assert _proxy_check_of(up, _reply(0, '{"configured": false}'))["login_ok"] is True
    assert fresh_proxy_record('{"configured": false}') is None
    assert fresh_proxy_record("noise\n" + json.dumps(up)) == up


def test_a_rejected_token_counts_a_failure_and_blocks_on_the_second() -> None:
    run, calls = _fake([_reply(1, REJECTED)] * 2)
    captured: list = []
    cli_run = _recording_cli(captured)

    check_login_on_host("shed", "user@shed", {}, NOW, run, cli_run)
    check_login_on_host("shed", "user@shed", captured[0], NOW, run, cli_run)

    assert [(v["login_ok"], v["login_failures"]) for v in captured] == [(None, 1), (False, 2)]
    assert captured[1]["reason"] == REJECTED_REASON
    assert len(calls) == 4


def test_a_failing_reply_without_a_reason_falls_back_to_the_exit_code_and_output() -> None:
    bare = '{"loggedIn": false, "tokenFile": true}'
    versions, _ = _check([_reply(1, bare)])

    assert versions["login_ok"] is None
    assert versions["reason"] == f"exit 1: {bare}"


def test_a_stderr_line_before_the_json_still_parses_as_logged_in() -> None:
    versions, _ = _check([_reply(0, LOGGED_IN, "warning: update available\n")])

    assert versions["login_ok"] is True
    assert versions["login_failures"] == 0


def test_the_loop_s_own_host_runs_the_verb_argv_directly_with_no_ssh(monkeypatch) -> None:
    monkeypatch.setattr(chair_login_check.socket, "gethostname", lambda: "host-b")
    run, calls = _fake([_reply(0, LOGGED_IN)])
    captured: list = []

    check_login_on_host("host-b", "user@host-b", {}, NOW, run, _recording_cli(captured))

    assert calls == [["cox", "setup", "token", "status", "--probe"], LANE]
    assert captured[0] == {"login_ok": True, "login_checked_at": NOW, "check": "claude_auth", "login_failures": 0, **PASSING_VERSIONS}


def test_a_different_host_than_the_loop_s_own_gets_the_ssh_wrapped_verb_argv(monkeypatch) -> None:
    monkeypatch.setattr(chair_login_check.socket, "gethostname", lambda: "host-b")
    run, calls = _fake([_reply(0, LOGGED_IN)])

    check_login_on_host("shed", "user@shed", {}, NOW, run, _recording_cli([]))

    assert calls == [ssh_argv("user@shed", VERB), ssh_argv("user@shed", LANE)]
    assert calls[0][: len(SSH_BOUND)] == SSH_BOUND


def test_the_argv_given_to_the_runner_never_contains_a_token(monkeypatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-secret")
    monkeypatch.setattr(chair_login_check.socket, "gethostname", lambda: "host-b")
    run, calls = _fake([_reply(0, LOGGED_IN)] * 2)

    check_login_on_host("host-b", "user@host-b", {}, NOW, run, _recording_cli([]))
    check_login_on_host("shed", "user@shed", {}, NOW, run, _recording_cli([]))

    parts = [part for argv in calls for part in argv]
    assert not any("sk-ant" in part or "OAUTH_TOKEN" in part for part in parts)


def test_a_claude_code_runner_call_builds_the_same_argv_and_never_calls_env_check_argv(monkeypatch) -> None:
    run, calls = _fake([_reply(0, LOGGED_IN)])
    captured: list = []

    def _boom(_var: str) -> list[str]:
        raise AssertionError("env_check_argv must not be called for the claude-code runner")

    monkeypatch.setattr(chair_login_check, "env_check_argv", _boom)

    check_login_on_host("shed", "user@shed", {}, NOW, run, _recording_cli(captured), runner="claude-code")

    assert calls == [ssh_argv("user@shed", VERB), ssh_argv("user@shed", LANE)]
    assert captured[0] == {"login_ok": True, "login_checked_at": NOW, "check": "claude_auth", "login_failures": 0, **PASSING_VERSIONS}


def test_one_unreadable_reply_stores_none_with_a_reason_and_does_not_block() -> None:
    versions, calls = _check([_reply(1, "", "connection refused")])

    assert versions["login_ok"] is None
    assert versions["login_failures"] == 1
    assert versions["reason"] == "exit 1: connection refused"
    assert len(calls) == 2


def test_a_second_unreadable_reply_blocks_the_host() -> None:
    versions, _ = _check([_reply(1, "", "connection refused")], {"login_ok": None, "login_failures": 1})

    assert versions["login_ok"] is False
    assert versions["login_failures"] == 2


def test_the_reason_keeps_only_the_first_200_characters_of_output() -> None:
    versions, _ = _check([_reply(7, "x" * 500)])

    assert versions["reason"] == "exit 7: " + "x" * 200


def test_login_ok_keeps_its_tuple_runner_contract() -> None:
    assert chair_login_check.probe_login("shed", "u@shed", lambda argv: (0, LOGGED_IN)) is True
    assert chair_login_check.probe_login("shed", "u@shed", lambda argv: (1, REJECTED)) is False
    assert chair_login_check.probe_login("shed", "u@shed", lambda argv: (1, "refused")) is None


def test_login_ok_runs_the_verb_without_the_probe_so_a_dashboard_poll_spends_no_turn(monkeypatch) -> None:
    monkeypatch.setattr(chair_login_check.socket, "gethostname", lambda: "host-b")
    seen: list = []

    def run(argv: list[str]) -> tuple[int, str]:
        seen.append(argv)
        return 0, LOGGED_IN

    chair_login_check.probe_login("shed", "u@shed", run)
    chair_login_check.probe_login("host-b", "", run)

    assert seen == [ssh_argv("u@shed", token_status_argv()), token_status_argv()]
    assert not any("--probe" in part for argv in seen for part in argv)


def test_an_env_vars_runner_with_every_variable_present_is_logged_in() -> None:
    def ssh_run(argv: list[str]) -> ArgvResult:
        return _reply(0, "some-secret-value\n")

    row = check_login_on_host(
        "shed", "user@shed", {}, NOW, ssh_run, lambda argv: {"versions_json": _versions_arg(argv)},
        runner="litellm", env_names=("MY_API_KEY",),
    )

    versions = row["versions_json"]
    assert versions["login_ok"] is True
    assert versions["check"] == "env_vars"
    assert versions["login_checked_at"] == NOW
    assert "reason" not in versions
    assert "login_failures" not in versions


def test_an_env_vars_runner_with_a_missing_variable_names_it_in_the_reason() -> None:
    row = check_login_on_host(
        "shed", "user@shed", {}, NOW, lambda argv: _reply(0, ""), lambda argv: {"versions_json": _versions_arg(argv)},
        runner="litellm", env_names=("MY_API_KEY",),
    )

    versions = row["versions_json"]
    assert versions["login_ok"] is False
    assert versions["check"] == "env_vars"
    assert "MY_API_KEY" in versions["reason"]


def test_an_env_vars_runner_on_an_unreachable_host_is_counted_unreachable_not_logged_out() -> None:
    captured: list = []
    check_login_on_host(
        "shed", "user@shed", {}, NOW,
        lambda argv: _reply(255, "", "ssh: connect to host x: Connection refused"),
        _recording_cli(captured),
        runner="litellm", env_names=("MY_API_KEY",),
    )

    assert captured == [{"unreachable_failures": 1, "login_checked_at": NOW, "reason": captured[0]["reason"]}]
    assert captured[0]["reason"].startswith("exit 255: ssh: connect to host x: Connection refused")


def test_an_env_vars_runner_whose_printenv_exits_1_is_missing_not_unreachable() -> None:
    captured: list = []
    check_login_on_host(
        "shed", "user@shed", {}, NOW, lambda argv: _reply(1, ""), _recording_cli(captured),
        runner="litellm", env_names=("MY_API_KEY",),
    )

    assert captured[0]["login_ok"] is False
    assert captured[0]["reason"] == "missing MY_API_KEY"


def test_an_env_vars_runner_with_no_env_names_is_not_logged_in_and_runs_only_the_lane_probe() -> None:
    calls: list = []

    def ssh_run(argv: list[str]) -> ArgvResult:
        calls.append(argv)
        return _reply(0, PASSING)

    row = check_login_on_host(
        "shed", "user@shed", {}, NOW, ssh_run, lambda argv: {"versions_json": _versions_arg(argv)}, runner="litellm"
    )

    assert row["versions_json"] == {
        "login_ok": False,
        "login_checked_at": NOW,
        "check": "env_vars",
        "reason": "no auth_env or endpoint_env configured",
        **PASSING_VERSIONS,
    }
    assert calls == [ssh_argv("user@shed", LANE)]  # no printenv, only the lane probe


def test_a_failed_check_stores_the_login_url_from_the_ssh_output() -> None:
    output = "# Tailscale SSH requires an additional check.\n# To authenticate, visit: https://login.tailscale.com/a/abc123\n"
    versions, _ = _check([_reply(255, "", output)])

    assert versions["login_ok"] is None
    assert versions["login_url"] == "https://login.tailscale.com/a/abc123"


def test_a_failed_check_with_no_url_stores_no_login_url_key() -> None:
    versions, _ = _check([_reply(1, "", "connection refused")])

    assert "login_url" not in versions


def test_a_passing_check_clears_a_stored_login_url() -> None:
    stored = {"login_ok": False, "login_url": "https://login.tailscale.com/a/abc123"}
    versions, _ = _check([_reply(0, LOGGED_IN)], stored)

    assert versions == {"login_ok": True, "login_checked_at": NOW, "check": "claude_auth", "login_failures": 0, **PASSING_VERSIONS}


TIMED_OUT = "ssh: timed out after 30s"
SET_STATE = host_cmd.set_state_argv("shed", "unreachable", "chair")


def _set_states(argvs: list) -> list:
    return [argv for argv in argvs if argv[:2] == ["host", "set-state"]]


def test_one_timed_out_reply_records_one_unreachable_failure_and_marks_nothing() -> None:
    run, calls = _fake([_reply(124, "", TIMED_OUT)])
    captured: list = []
    argvs: list = []

    row = check_login_on_host("shed", "user@shed", {"login_failures": 1}, NOW, run, _recording_cli(captured, argvs))

    assert captured == [{"unreachable_failures": 1, "login_checked_at": NOW, "reason": f"exit 124: {TIMED_OUT}"}]
    assert [argv[:3] for argv in argvs] == [["host", "login", "shed"]]
    assert "login_ok" not in captured[0]
    assert len(calls) == 1
    assert row == {"versions_json": captured[0]}


def test_a_second_timed_out_reply_in_a_row_adds_unreachable_since_and_sets_the_state() -> None:
    run, _ = _fake([_reply(124, "", TIMED_OUT)] * 2)
    captured: list = []
    argvs: list = []
    cli_run = _recording_cli(captured, argvs)

    check_login_on_host("shed", "user@shed", {}, NOW, run, cli_run)
    row = check_login_on_host("shed", "user@shed", captured[0], NOW, run, cli_run)

    assert captured[1]["unreachable_failures"] == 2
    assert captured[1]["unreachable_since"] == NOW
    assert "unreachable_since" not in captured[0]
    assert _set_states(argvs) == [SET_STATE]
    assert argvs[-1] == SET_STATE
    assert row == {"state": "unreachable"}


def test_a_rejected_token_twice_still_blocks_and_never_sets_the_state() -> None:
    run, _ = _fake([_reply(1, REJECTED)] * 2)
    captured: list = []
    argvs: list = []
    cli_run = _recording_cli(captured, argvs)

    check_login_on_host("shed", "user@shed", {}, NOW, run, cli_run)
    check_login_on_host("shed", "user@shed", captured[0], NOW, run, cli_run)

    assert [(v["login_ok"], v["login_failures"]) for v in captured] == [(None, 1), (False, 2)]
    assert all("unreachable_failures" not in v for v in captured)
    assert _set_states(argvs) == []


def test_a_permission_denied_255_reply_is_not_counted_unreachable() -> None:
    versions, _ = _check([_reply(255, "", "user@shed: Permission denied (publickey).")])

    assert versions["login_failures"] == 1
    assert versions["login_ok"] is None
    assert "unreachable_failures" not in versions


def test_a_pass_after_one_unreachable_check_clears_the_streak() -> None:
    run, _ = _fake([_reply(124, "", TIMED_OUT), _reply(0, LOGGED_IN)])
    captured: list = []
    cli_run = _recording_cli(captured)

    check_login_on_host("shed", "user@shed", {}, NOW, run, cli_run)
    check_login_on_host("shed", "user@shed", captured[0], NOW, run, cli_run)

    assert captured[1] == {"login_ok": True, "login_checked_at": NOW, "check": "claude_auth", "login_failures": 0, **PASSING_VERSIONS}


def test_a_refused_unreachable_login_write_is_the_answer_and_no_state_is_set_over_it() -> None:
    run, _ = _fake([_reply(124, "", TIMED_OUT)])
    argvs: list = []

    def refusing(argv: list[str]) -> dict:
        argvs.append(argv)
        return {"store_error": "store_cli exit 3: {}"}

    row = check_login_on_host("shed", "user@shed", {"unreachable_failures": 1}, NOW, run, refusing)

    assert row == {"store_error": "store_cli exit 3: {}"}
    assert _set_states(argvs) == []
