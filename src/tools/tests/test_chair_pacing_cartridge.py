"""The chair resolves pacing from the team cartridge, and keeps policy.pacing.json as a cache of it."""

from __future__ import annotations

import json
from pathlib import Path

from agent_tools import chair_cap, chair_capacity, dash_feed_sections, usage_window
from agent_tools.cli_usage import _resolved_pacing_policy

DEFAULT = usage_window.DEFAULT_POLICY


def _cartridge(cartridges_dir: Path, name: str, text: str) -> None:
    (cartridges_dir / name).mkdir(parents=True)
    (cartridges_dir / name / "cartridge.yaml").write_text(text, encoding="utf-8")


def _profile(cartridges_dir: Path, team: str = "team") -> dict[str, object]:
    return {"cartridges_dir": str(cartridges_dir), "team": team}


def _file(runs_dir: Path) -> dict[str, object]:
    return json.loads((runs_dir / "policy.pacing.json").read_text(encoding="utf-8"))


def test_cartridge_pacing_reads_the_mapping_or_none() -> None:
    assert chair_cap.cartridge_pacing("policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n") == {
        "weekly_hard_stop_fraction": 0.98,
    }
    assert chair_cap.cartridge_pacing("policy:\n  dispatch:\n    max_in_flight: 2\n") is None
    assert chair_cap.cartridge_pacing("policy:\n  pacing: 0.98\n") is None
    assert chair_cap.cartridge_pacing("policy: [unclosed") is None
    assert chair_cap.cartridge_pacing(None) is None


def test_merge_pacing_team_beats_parent_and_cartridge_beats_file() -> None:
    merged, source = chair_cap.merge_pacing(
        {"weekly_hard_stop_fraction": 0.98},
        [{"weekly_hard_stop_fraction": 0.95, "hard_stop_fraction": 0.9}, {"hard_stop_fraction": 0.8}],
        {"weekly_hard_stop_fraction": 0.93, "max_in_flight": 2},
    )
    assert merged == {"weekly_hard_stop_fraction": 0.98, "hard_stop_fraction": 0.9, "max_in_flight": 2}
    assert source == "cartridge"


def test_merge_pacing_source_is_file_or_default() -> None:
    assert chair_cap.merge_pacing(None, [], {"weekly_hard_stop_fraction": 0.93}) == (
        {"weekly_hard_stop_fraction": 0.93}, "file",
    )
    assert chair_cap.merge_pacing({"hard_stop_fraction": 0.9}, [None], {}) == ({"hard_stop_fraction": 0.9}, "default")
    assert chair_cap.merge_pacing(None, [], {}) == ({}, "default")


def test_cartridge_value_with_no_file_resolves_and_writes_the_cache(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n")
    policy = _resolved_pacing_policy(runs, _profile(cartridges))
    assert policy.weekly_hard_stop_fraction == 0.98
    assert _file(runs) == {"weekly_hard_stop_fraction": 0.98}


def test_stale_file_disagreeing_with_the_cartridge_loses_and_keeps_its_other_keys(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n")
    runs.mkdir()
    (runs / "policy.pacing.json").write_text(
        json.dumps({"weekly_hard_stop_fraction": 0.93, "max_in_flight": 2}), encoding="utf-8",
    )
    assert _resolved_pacing_policy(runs, _profile(cartridges)).weekly_hard_stop_fraction == 0.98
    assert _file(runs) == {"weekly_hard_stop_fraction": 0.98, "max_in_flight": 2}


def test_an_unchanged_cache_is_not_rewritten(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n")
    _resolved_pacing_policy(runs, _profile(cartridges))
    before = (runs / "policy.pacing.json").stat().st_mtime_ns
    _resolved_pacing_policy(runs, _profile(cartridges))
    assert (runs / "policy.pacing.json").stat().st_mtime_ns == before


def test_extends_chain_resolves_a_parent_value_and_the_team_key_wins(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "base", "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n    hard_stop_fraction: 0.9\n")
    _cartridge(cartridges, "team", "extends: [base]\npolicy:\n  pacing:\n    hard_stop_fraction: 0.8\n")
    policy = _resolved_pacing_policy(runs, _profile(cartridges))
    assert (policy.weekly_hard_stop_fraction, policy.hard_stop_fraction) == (0.98, 0.8)
    assert chair_capacity.chair_pacing(runs, _profile(cartridges))[1] == "cartridge"


def test_malformed_cartridge_falls_back_to_the_file(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy: [unclosed")
    runs.mkdir()
    (runs / "policy.pacing.json").write_text(json.dumps({"weekly_hard_stop_fraction": 0.93}), encoding="utf-8")
    assert _resolved_pacing_policy(runs, _profile(cartridges)).weekly_hard_stop_fraction == 0.93
    assert _file(runs) == {"weekly_hard_stop_fraction": 0.93}


def test_no_profile_and_a_profile_without_a_team_read_the_file_only(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    assert _resolved_pacing_policy(runs) == DEFAULT
    assert _resolved_pacing_policy(runs, {}) == DEFAULT
    assert not (runs / "policy.pacing.json").exists()
    runs.mkdir()
    (runs / "policy.pacing.json").write_text(json.dumps({"weekly_hard_stop_fraction": 0.93}), encoding="utf-8")
    assert _resolved_pacing_policy(runs).weekly_hard_stop_fraction == 0.93
    assert _resolved_pacing_policy(runs, {}).weekly_hard_stop_fraction == 0.93
    assert chair_capacity.chair_pacing(runs, {}) == ({"weekly_hard_stop_fraction": 0.93}, "file")


def test_an_unwritable_runs_dir_does_not_raise(tmp_path: Path) -> None:
    cartridges = tmp_path / "cartridges"
    _cartridge(cartridges, "team", "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n")
    blocker = tmp_path / "runs"
    blocker.write_text("a file where the runs directory should be", encoding="utf-8")
    assert _resolved_pacing_policy(blocker, _profile(cartridges)).weekly_hard_stop_fraction == 0.98


def test_the_dash_feed_reads_the_cartridge_weekly_stop_with_no_file(tmp_path: Path, monkeypatch) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n")
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: team\ncartridges_dir: {cartridges}\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_TOOLS_PROFILE", str(profile))
    assert dash_feed_sections._hard_stop_fraction(runs) == 0.98
    assert dash_feed_sections._pacing_policy(runs).weekly_hard_stop_fraction == 0.98


def test_the_lane_cap_reads_the_file_through_pacing_file(tmp_path: Path) -> None:
    (tmp_path / "policy.pacing.json").write_text(json.dumps({"max_in_flight": 2}), encoding="utf-8")
    assert chair_capacity.chair_max_in_flight(tmp_path, {}) == 2
    (tmp_path / "policy.pacing.json").write_text(json.dumps({"max_in_flight": True}), encoding="utf-8")
    assert chair_capacity.chair_max_in_flight(tmp_path, {}) == chair_capacity.DEFAULT_MAX_IN_FLIGHT
