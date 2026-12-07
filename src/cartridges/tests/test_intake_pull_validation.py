"""`intake.pull` and `intake.pull_label`: loading a cartridge that sets them."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core.cartridge import CartridgeError, load
from core.skills import index_from_roots

REPO = Path(__file__).resolve().parent.parent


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
