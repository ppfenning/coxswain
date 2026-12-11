"""`child_env` in gateway mode: the gateway variables in, the OAuth token out, the default path untouched."""

from __future__ import annotations

from runner.claude_scratch import child_env, gateway_mode

GATEWAY = {"ANTHROPIC_BASE_URL": "https://gw.example/v1", "ANTHROPIC_AUTH_TOKEN": "gw-key"}
BASE = {"PATH": "p"}
OAUTH = "CLAUDE_CODE_OAUTH_TOKEN"


def test_forced_gateway_sets_the_gateway_variables_and_no_oauth_variable() -> None:
    env = child_env({**BASE, **GATEWAY}, "/bin/bash", None, {"auth": "gateway"})
    assert env == {"PATH": "p", "SHELL": "/bin/bash", **GATEWAY}


def test_forced_gateway_reads_the_variables_the_profile_names() -> None:
    environ = {**BASE, "MY_URL": "https://other/v1", "MY_KEY": "k2"}
    profile = {"auth": "gateway", "base_url_env": "MY_URL", "api_key_env": "MY_KEY"}
    assert child_env(environ, None, None, profile) == {
        **environ,
        "ANTHROPIC_BASE_URL": "https://other/v1",
        "ANTHROPIC_AUTH_TOKEN": "k2",
    }


def test_forced_gateway_drops_an_oauth_token_from_the_environment_and_the_token_file() -> None:
    environ = {**BASE, **GATEWAY, OAUTH: "from-env"}
    env = child_env(environ, None, "from-file", {"auth": "gateway"})
    assert OAUTH not in env
    assert env["ANTHROPIC_AUTH_TOKEN"] == "gw-key"
    assert environ[OAUTH] == "from-env"


def test_auto_detected_gateway_with_both_default_variables_and_no_oauth_token() -> None:
    environ = {**BASE, **GATEWAY}
    assert gateway_mode(environ, {}, None) is True
    assert child_env(environ, None, None, {}) == environ


def test_an_oauth_token_in_the_environment_keeps_the_default_path() -> None:
    environ = {**BASE, **GATEWAY, OAUTH: "from-env"}
    assert gateway_mode(environ, {}, None) is False
    assert child_env(environ, "/bin/bash", None, {}) == child_env(environ, "/bin/bash")


def test_a_stored_token_file_keeps_the_default_path() -> None:
    environ = {**BASE, **GATEWAY}
    assert gateway_mode(environ, {}, "from-file") is False
    assert child_env(environ, None, "from-file", {}) == {**environ, OAUTH: "from-file"}


def test_one_default_variable_alone_is_not_a_gateway() -> None:
    assert gateway_mode({**BASE, "ANTHROPIC_BASE_URL": "u"}, {}, None) is False


def test_another_auth_value_is_never_a_gateway() -> None:
    assert gateway_mode({**BASE, **GATEWAY}, {"auth": "oauth"}, None) is False


def test_the_default_profile_returns_the_mapping_it_always_did() -> None:
    environ = {**BASE, "SHELL": "/usr/bin/zsh"}
    assert child_env(environ, "/bin/bash", None, {}) == child_env(environ, "/bin/bash")
    assert child_env(environ, "/bin/bash", "t", {}) == {"PATH": "p", "SHELL": "/bin/bash", OAUTH: "t"}


def test_model_ids_and_tool_grants_in_the_profile_do_not_change_the_environment() -> None:
    environ = {**BASE, **GATEWAY}
    profile = {"auth": "gateway", "tiers": {"fast": "gw/some-model"}, "tools": {"builder": ["Bash"]}}
    assert child_env(environ, None, None, profile) == child_env(environ, None, None, {"auth": "gateway"})
