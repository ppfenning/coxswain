from __future__ import annotations

from runner.claude_scratch import child_env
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


def test_one_proxy_variable_without_the_other_leaves_no_login_and_no_endpoint_for_a_host_the_beat_holds() -> None:
    assert child_env({**BASE, **LOGINS, "COX_PROXY_URL": URL}, None, "fake-given-token") == BASE
    assert child_env({**BASE, **LOGINS, "COX_PROXY_TOKEN": HOST_TOKEN}, None, "fake-given-token") == BASE


def test_neither_proxy_variable_gives_the_old_result() -> None:
    environ = {**BASE, **LOGINS}
    assert child_env(environ, None) == environ
    assert child_env(environ, "/bin/bash", "fake-given-token") == {
        **environ,
        "SHELL": "/bin/bash",
        TOKEN_ENV: "fake-given-token",
    }
