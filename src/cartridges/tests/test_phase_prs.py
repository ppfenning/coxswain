"""`landing_areas.phase_prs`: how the phases of an epic land, `merge` (default) or `stacked`."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.cartridge import apply_overlay, load, overlay_errors
from core.landing import landing_config_problems, landing_settings, resolve_phase_prs

REFUSAL = "project layer overlay refuses landing_areas.phase_prs: must be one of 'merge', 'stacked', got 'sideways'"


def test_an_absent_key_resolves_to_merge() -> None:
    assert resolve_phase_prs({}) == "merge"
    assert resolve_phase_prs({"landing_areas": {"land_at": "task"}}) == "merge"


def test_stacked_resolves_to_stacked() -> None:
    assert resolve_phase_prs({"landing_areas": {"phase_prs": "stacked"}}) == "stacked"


def test_an_unknown_value_raises_naming_the_key_and_the_allowed_values() -> None:
    with pytest.raises(ValueError) as exc:
        resolve_phase_prs({"landing_areas": {"phase_prs": "sideways"}})
    assert str(exc.value) == "landing_areas.phase_prs must be one of 'merge', 'stacked', got 'sideways'"


def test_landing_settings_reports_the_value() -> None:
    assert landing_settings({"landing_areas": {"phase_prs": "stacked"}})["phase_prs"] == "stacked"
    assert landing_settings({})["phase_prs"] == "merge"


def test_landing_config_problems_reports_a_bad_value_with_the_other_keys() -> None:
    problems = landing_config_problems({"phase_prs": "sideways", "phase_cap": 0})
    assert "landing_areas.phase_prs must be one of 'merge', 'stacked', got 'sideways'" in problems
    assert len(problems) == 2


def test_an_overlay_carrying_stacked_is_accepted_and_merged_beside_land_at() -> None:
    overlay = {"landing_areas": {"phase_prs": "stacked"}}
    assert overlay_errors(overlay) == []
    merged = apply_overlay({"landing_areas": {"land_at": "task"}}, overlay)
    assert merged["landing_areas"] == {"land_at": "task", "phase_prs": "stacked"}


def test_an_overlay_carrying_sideways_yields_the_exact_refusal() -> None:
    assert overlay_errors({"landing_areas": {"phase_prs": "sideways"}}) == [REFUSAL]


def test_loading_a_project_overlay_with_stacked_resolves_stacked(cartridges: Path, skill_index) -> None:
    overlay = {"landing_areas": {"phase_prs": "stacked"}}
    resolved = load("acme", cartridges, skill_index=skill_index, overlay=overlay)
    assert resolved["landing_areas"]["phase_prs"] == "stacked"
    assert resolve_phase_prs(resolved) == "stacked"


def test_a_cartridge_without_the_key_resolves_to_merge(cartridges: Path, skill_index) -> None:
    assert resolve_phase_prs(load("acme", cartridges, skill_index=skill_index)) == "merge"
