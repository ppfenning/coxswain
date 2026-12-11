"""providers/claude-code.yaml, resolved the way the runner reads it: a bare
YAML load, since nothing in this repo parses the provider profile today."""

from __future__ import annotations

from pathlib import Path

import yaml

PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parent.parent / "providers" / "claude-code.yaml").read_text()
)


def test_the_profile_parses() -> None:
    assert PROFILE["profile"] == "claude-code"


def test_style_pass_carries_write_tools_and_no_bash() -> None:
    assert set(PROFILE["tools"]["style_pass"]) == {"Read", "Write", "Edit", "Grep", "Glob"}


def test_style_pass_role_budget_exceeds_the_standard_tier() -> None:
    assert PROFILE["role_budget_usd"]["style_pass"] > PROFILE["budget_usd"]["standard"]


def test_sweep_plan_carries_read_only_tools_and_deep_tier() -> None:
    assert set(PROFILE["tools"]["sweep_plan"]) == {"Read", "Grep", "Glob"}
    assert PROFILE["defaults"]["sweep_plan"] == "judge"
    assert PROFILE["role_budget_usd"]["sweep_plan"] == 1.50


def test_sweep_build_carries_the_standard_build_tool_grant_and_tier() -> None:
    assert set(PROFILE["tools"]["sweep_build"]) == set(PROFILE["tools"]["build"])
    assert PROFILE["defaults"]["sweep_build"] == "reason"
    assert PROFILE["role_budget_usd"]["sweep_build"] == 2.00


def test_triage_role_budget_is_eighty_cents() -> None:
    assert PROFILE["role_budget_usd"]["triage"] == 0.80


LOCAL_PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parent.parent / "providers" / "local-oss.yaml").read_text()
)


def test_the_local_oss_profile_parses() -> None:
    assert LOCAL_PROFILE["profile"] == "local-oss"


def test_local_oss_capabilities_are_false_until_measured() -> None:
    caps = LOCAL_PROFILE["capabilities"]
    assert set(caps) == {"structured_output", "tool_use", "resume", "streaming", "max_context"}
    assert caps["structured_output"] is False
    assert caps["tool_use"] is False
    assert caps["resume"] is False
    assert caps["streaming"] is False


def test_local_oss_defaults_are_classes_and_overrides_are_declared_tiers() -> None:
    assert set(LOCAL_PROFILE["defaults"].values()) <= {"extract", "reason", "judge", "frontier"}
    assert set(LOCAL_PROFILE["tier_overrides"].values()) <= set(LOCAL_PROFILE["tiers"])


def test_local_oss_role_budgets_match_claude_code_for_the_shared_roles() -> None:
    for role in ("review_charter", "review_adversary", "triage", "build"):
        assert LOCAL_PROFILE["role_budget_usd"][role] == PROFILE["role_budget_usd"][role]


def test_local_oss_defaults_are_copied_verbatim_from_claude_code() -> None:
    assert LOCAL_PROFILE["defaults"] == PROFILE["defaults"]


ANTHROPIC_PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parent.parent / "providers" / "anthropic-default.yaml").read_text()
)

GRAPH_ROLES = (
    "decompose",
    "dispatch",
    "handoff",
    "reconcile",
    "retro",
    "scope_epic",
    "triage",
    "validate_chunk",
    "validate_phase",
)


def test_claude_code_defaults_record_the_graph_roles_at_todays_classes() -> None:
    defaults = PROFILE["defaults"]
    assert set(GRAPH_ROLES) <= set(defaults)
    assert defaults["validate_phase"] == "judge"
    assert defaults["retro"] == "judge"
    assert defaults["triage"] == "judge"


def test_anthropic_default_defaults_record_the_graph_roles_at_todays_classes() -> None:
    defaults = ANTHROPIC_PROFILE["defaults"]
    assert set(GRAPH_ROLES) <= set(defaults)
    assert defaults["validate_phase"] == "judge"
    assert defaults["retro"] == "judge"
    assert defaults["triage"] == "judge"


def test_local_oss_defaults_record_the_graph_roles_at_todays_classes() -> None:
    defaults = LOCAL_PROFILE["defaults"]
    assert set(GRAPH_ROLES) <= set(defaults)
    assert defaults["validate_phase"] == "judge"
    assert defaults["retro"] == "judge"
    assert defaults["triage"] == "judge"


GATEWAY_PATH = Path(__file__).resolve().parent.parent / "providers" / "claude-code-gateway.yaml"
GATEWAY_PROFILE = yaml.safe_load(GATEWAY_PATH.read_text())


def test_the_gateway_profile_reports_runner_and_auth() -> None:
    assert GATEWAY_PROFILE["profile"] == "claude-code-gateway"
    assert GATEWAY_PROFILE["runner"] == "claude-code"
    assert GATEWAY_PROFILE["command"] == "claude"
    assert GATEWAY_PROFILE["auth"] == "gateway"
    assert GATEWAY_PROFILE["base_url_env"] == "ANTHROPIC_BASE_URL"
    assert GATEWAY_PROFILE["api_key_env"] == "ANTHROPIC_AUTH_TOKEN"


def test_the_gateway_profile_names_placeholder_models_not_claude_aliases() -> None:
    assert GATEWAY_PROFILE["tiers"] == {
        "cheap": "gateway-small",
        "standard": "gateway-medium",
        "deep": "gateway-large",
    }
    assert GATEWAY_PROFILE["classes"] == {
        "extract": ["gateway-small"],
        "reason": ["gateway-medium"],
        "judge": ["gateway-large"],
        "frontier": ["gateway-large"],
    }


def test_the_gateway_profile_copies_the_claude_code_grants_budgets_and_effort() -> None:
    for key in (
        "tools",
        "effort",
        "budget_usd",
        "role_budget_usd",
        "role_ceiling_usd",
        "tier_overrides",
        "defaults",
    ):
        assert GATEWAY_PROFILE[key] == PROFILE[key], key


def test_the_gateway_profile_grants_bash_only_to_the_build_roles() -> None:
    def with_bash(profile: dict) -> set[str]:
        return {role for role, tools in profile["tools"].items() if "Bash" in tools}

    assert with_bash(GATEWAY_PROFILE) == {"build", "sweep_build"}
    assert with_bash(PROFILE) == {"build", "sweep_build"}


def test_the_gateway_profile_file_carries_no_url() -> None:
    text = GATEWAY_PATH.read_text()
    assert "http://" not in text
    assert "https://" not in text


def test_no_provider_profile_turns_system_one_on() -> None:
    for profile in (PROFILE, LOCAL_PROFILE, ANTHROPIC_PROFILE, GATEWAY_PROFILE):
        assert "system_one" not in profile


def test_a_build_has_a_6_dollar_runaway_ceiling_above_its_guide():
    assert PROFILE["role_ceiling_usd"] == {"build": 6.0}
    assert PROFILE["role_ceiling_usd"]["build"] > PROFILE["role_budget_usd"]["build"]
