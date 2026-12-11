from pathlib import Path

from agent_tools.budget import effective_monthly_budget, profile_monthly_budget
from agent_tools.claude_token import gateway_login_report, gateway_probe_target

URL = "http://gateway.invalid"
GATEWAY_ENV = {"ANTHROPIC_BASE_URL": URL, "ANTHROPIC_AUTH_TOKEN": "key"}


def test_a_gateway_profile_with_no_token_file_is_probed_at_the_variables_it_names() -> None:
    profile = {"auth": "gateway", "base_url_env": "GW_URL", "api_key_env": "GW_KEY"}
    assert gateway_probe_target(profile, {"GW_URL": URL, "GW_KEY": "k"}, None) == (URL, "k")


def test_both_default_variables_with_no_token_make_a_gateway_host() -> None:
    assert gateway_probe_target({}, GATEWAY_ENV, None) == (URL, "key")


def test_a_stored_token_keeps_the_default_login_path() -> None:
    assert gateway_probe_target({}, GATEWAY_ENV, "stored") is None


def test_a_passing_probe_is_logged_in_and_never_names_a_token_file() -> None:
    assert gateway_login_report(0, "") == {"loggedIn": True, "mode": "gateway", "reason": None}


def test_a_failing_probe_is_not_logged_in_and_does_not_claim_a_missing_token_file() -> None:
    report = gateway_login_report(1, "HTTP 401")
    assert report["loggedIn"] is False
    assert "tokenFile" not in report
    assert "no token file" not in report["reason"]


def test_a_gateway_profile_opts_out_of_the_monthly_budget() -> None:
    assert effective_monthly_budget(100.0, {"monthly_budget_exempt": True}) is None
    assert effective_monthly_budget(100.0, {}) == 100.0


def test_the_named_provider_profile_decides_whether_the_monthly_budget_applies(tmp_path: Path) -> None:
    exempt, seat = tmp_path / "gateway.yaml", tmp_path / "seat.yaml"
    exempt.write_text("monthly_budget_exempt: true\n", encoding="utf-8")
    seat.write_text("runner: claude-code\n", encoding="utf-8")
    assert profile_monthly_budget({"provider_profile": str(exempt), "monthly_budget_usd": 100.0}) is None
    assert profile_monthly_budget({"provider_profile": str(seat), "monthly_budget_usd": 100.0}) == 100.0
    assert profile_monthly_budget({"monthly_budget_usd": 100.0}) == 100.0
