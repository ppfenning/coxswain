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


PROVIDERS = Path(__file__).resolve().parent.parent / "providers"
ANTIGRAVITY = yaml.safe_load((PROVIDERS / "antigravity.yaml").read_text())
CATALOG = yaml.safe_load((PROVIDERS / "catalog.yaml").read_text())
READ_ONLY = {"Read", "Grep", "Glob"}


def test_no_provider_profile_turns_system_one_on() -> None:
    for profile in (PROFILE, LOCAL_PROFILE, ANTHROPIC_PROFILE, ANTIGRAVITY):
        assert "system_one" not in profile


def test_the_antigravity_profile_names_its_runner_and_command() -> None:
    assert ANTIGRAVITY["profile"] == "antigravity"
    assert ANTIGRAVITY["runner"] == "antigravity_cli_runner"
    assert ANTIGRAVITY["command"] == "agy"
    assert not (PROVIDERS / "gemini.yaml").exists()


def test_the_antigravity_profile_maps_all_three_tiers() -> None:
    assert set(ANTIGRAVITY["tiers"]) == {"cheap", "standard", "deep"}
    assert set(ANTIGRAVITY["classes"]) == {"extract", "reason", "judge", "frontier"}


def test_the_antigravity_profile_names_every_role_claude_code_names() -> None:
    for block in ("tools", "defaults", "role_budget_usd", "role_ceiling_usd", "tier_overrides"):
        assert set(ANTIGRAVITY[block]) == set(PROFILE[block]), block
    assert ANTIGRAVITY["defaults"] == PROFILE["defaults"]


def test_antigravity_read_only_roles_hold_read_tools_and_writers_match_claude_code() -> None:
    assert ANTIGRAVITY["tools"] == PROFILE["tools"]
    read_only = {r for r, t in ANTIGRAVITY["tools"].items() if set(t) == READ_ONLY}
    assert {"plan", "review_charter", "review_adversary", "review_phase", "arbitrate"} <= read_only
    writers = set(ANTIGRAVITY["tools"]) - read_only
    assert writers == {"build", "sweep_build", "style_pass", "work_item_arm", "work_state_arm", "docs_apply_arm"}


def test_antigravity_declares_the_capabilities_the_runner_has() -> None:
    caps = ANTIGRAVITY["capabilities"]
    assert set(caps) == set(LOCAL_PROFILE["capabilities"])
    assert caps["structured_output"] is True
    assert caps["tool_use"] is True
    assert caps["resume"] is False


def test_every_antigravity_tier_and_class_model_has_a_catalog_entry() -> None:
    ids = {m["id"] for m in CATALOG["models"]}
    named = set(ANTIGRAVITY["tiers"].values()) | {m for ms in ANTIGRAVITY["classes"].values() for m in ms}
    assert named <= ids


def test_antigravity_catalog_entries_carry_the_claude_fields_with_empty_prices() -> None:
    by_id = {m["id"]: m for m in CATALOG["models"]}
    claude_keys = set(by_id["claude-opus-5-5"])
    for model in ANTIGRAVITY["tiers"].values():
        assert set(by_id[model]) == claude_keys
        assert set(by_id[model]["price"].values()) == {None}


def test_a_build_has_a_6_dollar_runaway_ceiling_above_its_guide():
    assert PROFILE["role_ceiling_usd"] == {"build": 6.0}
    assert PROFILE["role_ceiling_usd"]["build"] > PROFILE["role_budget_usd"]["build"]
