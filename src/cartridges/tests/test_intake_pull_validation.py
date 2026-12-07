"""`intake.pull` and `intake.pull_label`: the validator's rules, then loading a cartridge that sets them."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core.cartridge import CartridgeError, _intake_problems, _merge, load
from core.skills import index_from_roots

REPO = Path(__file__).resolve().parent.parent


def test_no_intake_key_is_clean() -> None:
    assert _intake_problems({}) == []


def test_pull_off_is_clean() -> None:
    assert _intake_problems({"intake": {"pull": "off"}}) == []


def test_pull_explicit_with_a_label_is_clean() -> None:
    assert _intake_problems({"intake": {"pull": "explicit", "pull_label": "chair"}}) == []


def test_intake_that_is_not_a_mapping_is_named() -> None:
    assert _intake_problems({"intake": "on"}) == ["intake must be a mapping, got str"]


def test_the_older_intake_source_list_is_not_a_problem() -> None:
    assert _intake_problems({"intake": [{"source": "manual", "kind": "ideas"}]}) == []


def test_an_unknown_pull_names_the_key_the_value_and_the_allowed_values() -> None:
    assert _intake_problems({"intake": {"pull": "sometimes"}}) == [
        "intake.pull is set to unknown value 'sometimes'; must be one of off, on, explicit"
    ]


def test_a_bare_yaml_boolean_pull_says_to_quote_it() -> None:
    (problem,) = _intake_problems(yaml.safe_load("intake: {pull: off}"))
    assert "unknown value 'False'" in problem
    assert "quote it" in problem


@pytest.mark.parametrize("intake", [{"pull": "explicit"}, {"pull": "explicit", "pull_label": "  "}])
def test_explicit_with_a_missing_or_blank_label_names_pull_label(intake: dict[str, str]) -> None:
    assert _intake_problems({"intake": intake}) == [
        "intake.pull is 'explicit' but intake.pull_label is missing or blank; set a non-empty string"
    ]


def test_a_label_that_is_not_a_string_is_one_problem_even_under_explicit() -> None:
    assert _intake_problems({"intake": {"pull": "explicit", "pull_label": 7}}) == [
        "intake.pull_label must be a string, got int"
    ]


def test_a_label_that_is_not_a_string_is_named_under_on() -> None:
    assert _intake_problems({"intake": {"pull": "on", "pull_label": 3}}) == [
        "intake.pull_label must be a string, got int"
    ]


def test_a_team_sets_pull_without_restating_the_base() -> None:
    base = {"intake": {"pull": "on"}, "version": 1}
    assert _merge(base, {"intake": {"pull": "off"}})["intake"] == {"pull": "off"}
    assert _merge(base, {"intake": {"pull_label": "chair"}})["intake"] == {"pull": "on", "pull_label": "chair"}


def _set_intake(cartridges: Path, intake: object) -> None:
    path = cartridges / "acme" / "cartridge.yaml"
    config = yaml.safe_load(path.read_text())
    config["intake"] = intake
    path.write_text(yaml.safe_dump(config), encoding="utf-8")


def test_loading_a_cartridge_with_an_unknown_pull_is_refused_naming_the_key(cartridges: Path, skill_index) -> None:
    _set_intake(cartridges, {"pull": "sometimes"})
    with pytest.raises(CartridgeError, match="intake.pull is set to unknown value 'sometimes'"):
        load("acme", cartridges, skill_index=skill_index)


def test_loading_explicit_without_a_label_is_refused_naming_the_key(cartridges: Path, skill_index) -> None:
    _set_intake(cartridges, {"pull": "explicit"})
    with pytest.raises(CartridgeError, match="intake.pull_label is missing or blank"):
        load("acme", cartridges, skill_index=skill_index)


def test_loading_pull_off_is_clean(cartridges: Path, skill_index) -> None:
    _set_intake(cartridges, {"pull": "off"})
    assert load("acme", cartridges, skill_index=skill_index)["intake"] == {"pull": "off"}


def test_loading_explicit_with_a_label_is_clean(cartridges: Path, skill_index) -> None:
    _set_intake(cartridges, {"pull": "explicit", "pull_label": "chair"})
    assert load("acme", cartridges, skill_index=skill_index)["intake"] == {"pull": "explicit", "pull_label": "chair"}


def test_loading_a_cartridge_with_no_intake_key_is_clean(cartridges: Path, skill_index) -> None:
    assert "intake" not in load("acme", cartridges, skill_index=skill_index)


def test_the_base_cartridge_declares_pull_on_as_the_string() -> None:
    base = yaml.safe_load((REPO / "cartridges" / "base" / "cartridge.yaml").read_text(encoding="utf-8"))
    assert base["intake"] == {"pull": "on"}


def test_the_local_cartridge_with_its_source_list_still_loads() -> None:
    resolved = load("local", REPO / "cartridges", skill_index=index_from_roots([REPO / "skills-plugins"]))
    assert resolved["intake"][0] == {"source": "manual", "kind": "ideas"}
