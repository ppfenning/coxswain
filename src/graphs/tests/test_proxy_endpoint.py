from __future__ import annotations

from runner.claude_scratch import child_env, proxy_login
from runner.claude_token import TOKEN_ENV

URL = "https://proxy.example.test"
HOST_TOKEN = "host-token-1"
LOGINS = {
    "ANTHROPIC_API_KEY": "fake-api-key",
    TOKEN_ENV: "fake-oauth-token",
    "ANTHROPIC_BASE_URL": "https://stale.example.test",
    "ANTHROPIC_AUTH_TOKEN": "fake-stale-bearer",
}
BASE = {"PATH": "p", "SHELL": "/usr/bin/zsh"}


def test_both_proxy_variables_give_the_endpoint_and_token_and_no_local_login() -> None:
    environ = {**BASE, **LOGINS, "COX_PROXY_URL": URL, "COX_PROXY_TOKEN": HOST_TOKEN}
    assert child_env(environ, "/bin/bash", "fake-given-token") == {
        "PATH": "p",
        "SHELL": "/bin/bash",
        "ANTHROPIC_BASE_URL": "https://proxy.example.test/claude",
        "ANTHROPIC_AUTH_TOKEN": HOST_TOKEN,
    }


def test_a_trailing_slash_on_the_proxy_url_gives_no_double_slash() -> None:
    environ = {"COX_PROXY_URL": URL + "/", "COX_PROXY_TOKEN": HOST_TOKEN}
    assert child_env(environ, None)["ANTHROPIC_BASE_URL"] == "https://proxy.example.test/claude"


def test_only_the_url_leaves_no_login_and_no_endpoint() -> None:
    environ = {**BASE, **LOGINS, "COX_PROXY_URL": URL}
    assert child_env(environ, None, "fake-given-token") == BASE


def test_only_the_token_leaves_no_login_and_no_endpoint() -> None:
    environ = {**BASE, **LOGINS, "COX_PROXY_TOKEN": HOST_TOKEN}
    assert child_env(environ, "/bin/bash", "fake-given-token") == {"PATH": "p", "SHELL": "/bin/bash"}


def test_an_empty_proxy_variable_counts_as_unset() -> None:
    environ = {**BASE, "COX_PROXY_URL": URL, "COX_PROXY_TOKEN": ""}
    assert child_env(environ, None) == BASE


def test_neither_proxy_variable_gives_the_old_result() -> None:
    environ = {**BASE, **LOGINS}
    assert child_env(environ, None) == environ
    assert child_env(environ, "/bin/bash", "fake-given-token") == {
        **environ,
        "SHELL": "/bin/bash",
        TOKEN_ENV: "fake-given-token",
    }


def test_proxy_login_reads_the_three_states() -> None:
    assert proxy_login({}) is None
    assert proxy_login({"COX_PROXY_URL": URL}) == {}
    assert proxy_login({"COX_PROXY_URL": URL, "COX_PROXY_TOKEN": HOST_TOKEN}) == {
        "ANTHROPIC_BASE_URL": "https://proxy.example.test/claude",
        "ANTHROPIC_AUTH_TOKEN": HOST_TOKEN,
    }
