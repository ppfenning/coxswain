from __future__ import annotations

from runner.claude_scratch import child_env, lane_and_run, run_header_line, with_run_header

PROXY = {"COX_PROXY_URL": "https://proxy.example.test", "COX_PROXY_TOKEN": "host-token-1"}
HEADERS = "ANTHROPIC_CUSTOM_HEADERS"


def test_run_header_line_names_lane_and_run() -> None:
    assert run_header_line("lane-a", "run-1") == "x-cox-run: lane-a/run-1"


def test_with_run_header_appends_after_existing_lines_and_ignores_an_empty_one() -> None:
    assert with_run_header("", "x-cox-run: a/b") == "x-cox-run: a/b"
    assert with_run_header("X-Team: t", "x-cox-run: a/b") == "X-Team: t\nx-cox-run: a/b"
    assert with_run_header("X-Team: t\n", "x-cox-run: a/b") == "X-Team: t\nx-cox-run: a/b"


def test_lane_and_run_split_the_runner_id() -> None:
    assert lane_and_run("run-1:phase-a") == ("phase-a", "run-1")
    assert lane_and_run("run-1:phase-a:task-2") == ("phase-a", "run-1")
    assert lane_and_run("run-1") == (None, "run-1")
    assert lane_and_run(None) == (None, None)


def test_proxy_mode_carries_the_run_header() -> None:
    env = child_env({"PATH": "p", **PROXY}, None, None, "lane-a", "run-1")
    assert env[HEADERS] == "x-cox-run: lane-a/run-1"


def test_proxy_mode_keeps_an_existing_custom_header_before_the_run_header() -> None:
    env = child_env({"PATH": "p", HEADERS: "X-Team: t", **PROXY}, None, None, "lane-a", "run-1")
    assert env[HEADERS] == "X-Team: t\nx-cox-run: lane-a/run-1"


def test_proxy_mode_without_lane_or_run_sets_no_header() -> None:
    assert HEADERS not in child_env({"PATH": "p", **PROXY}, None)
    assert HEADERS not in child_env({"PATH": "p", **PROXY}, None, None, None, "run-1")
    assert HEADERS not in child_env({"PATH": "p", **PROXY}, None, None, "lane-a", None)


def test_outside_proxy_mode_the_environment_is_unchanged() -> None:
    environ = {"PATH": "p", HEADERS: "X-Team: t"}
    assert child_env(environ, "/bin/bash", "fake-token", "lane-a", "run-1") == child_env(environ, "/bin/bash", "fake-token")


def test_half_configured_proxy_sets_no_header() -> None:
    env = child_env({"PATH": "p", "COX_PROXY_URL": "https://proxy.example.test"}, None, None, "lane-a", "run-1")
    assert HEADERS not in env
