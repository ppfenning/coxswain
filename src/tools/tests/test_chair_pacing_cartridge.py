"""The chair resolves pacing from the team cartridge over policy.pacing.json, and never writes that file."""

from __future__ import annotations

import json
from pathlib import Path

from agent_tools import chair_cap, chair_capacity, cli_chair, dash_feed_sections, usage_window
from agent_tools.cli_usage import _resolved_pacing_policy, pacing_from, resolve_pacing

DEFAULT = usage_window.DEFAULT_POLICY
WEEKLY_98 = "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n"


def _cartridge(cartridges_dir: Path, name: str, text: str) -> None:
    (cartridges_dir / name).mkdir(parents=True)
    (cartridges_dir / name / "cartridge.yaml").write_text(text, encoding="utf-8")


def _profile(cartridges_dir: Path, team: str = "team") -> dict[str, object]:
    return {"cartridges_dir": str(cartridges_dir), "team": team}


def _write_file(runs_dir: Path, body: dict[str, object]) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / "policy.pacing.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_cartridge_pacing_reads_the_mapping_or_none() -> None:
    assert chair_cap.cartridge_pacing(WEEKLY_98) == {"weekly_hard_stop_fraction": 0.98}
    assert chair_cap.cartridge_pacing("policy:\n  dispatch:\n    max_in_flight: 2\n") is None
    assert chair_cap.cartridge_pacing("policy:\n  pacing: 0.98\n") is None
    assert chair_cap.cartridge_pacing("policy: [unclosed") is None
    assert chair_cap.cartridge_pacing(None) is None


def test_merge_pacing_team_beats_parent_and_cartridge_beats_file() -> None:
    declared = chair_cap.cartridge_only_pacing(
        {"weekly_hard_stop_fraction": 0.98},
        [{"weekly_hard_stop_fraction": 0.95, "hard_stop_fraction": 0.9}, {"hard_stop_fraction": 0.8}],
    )
    merged, source, ignored = chair_cap.merge_pacing(declared, {"weekly_hard_stop_fraction": 0.93, "max_in_flight": 2})
    assert merged == {"weekly_hard_stop_fraction": 0.98, "hard_stop_fraction": 0.9, "max_in_flight": 2}
    assert (source, ignored) == ("cartridge", [])


def test_valid_weekly_stop_is_a_finite_number_in_zero_exclusive_to_one() -> None:
    assert all(chair_cap.valid_weekly_stop(v) for v in (0.98, 1, 1.0, 0.01))
    assert not any(chair_cap.valid_weekly_stop(v) for v in (98, 0, -1, 1.01, "98%", True, None, float("nan"), float("inf")))


def test_merge_pacing_source_is_file_or_default() -> None:
    assert chair_cap.merge_pacing({}, {"weekly_hard_stop_fraction": 0.93}) == ({"weekly_hard_stop_fraction": 0.93}, "file", [])
    assert chair_cap.merge_pacing({"hard_stop_fraction": 0.9}, {}) == ({"hard_stop_fraction": 0.9}, "default", [])
    assert chair_cap.merge_pacing({}, {}) == ({}, "default", [])


def test_merge_pacing_source_is_default_when_no_layer_holds_a_valid_stop() -> None:
    stop = "weekly_hard_stop_fraction"
    assert chair_cap.merge_pacing({stop: "98%"}, {}) == ({}, "default", ["cartridge value '98%' ignored"])
    assert chair_cap.merge_pacing({stop: True}, {}) == ({}, "default", ["cartridge value True ignored"])
    assert chair_cap.merge_pacing({stop: None}, {}) == ({}, "default", ["cartridge value None ignored"])
    assert chair_cap.merge_pacing({stop: 98}, {}) == ({}, "default", ["cartridge value 98 ignored"])
    assert chair_cap.merge_pacing({stop: 0}, {}) == ({}, "default", ["cartridge value 0 ignored"])
    assert chair_cap.merge_pacing({stop: -1}, {stop: 98}) == ({}, "default", ["cartridge value -1 ignored", "file value 98 ignored"])


def test_merge_pacing_reports_a_file_stop_that_fails_validation() -> None:
    stop = "weekly_hard_stop_fraction"
    assert chair_cap.merge_pacing({}, {stop: 98}) == ({}, "default", ["file value 98 ignored"])
    assert chair_cap.merge_pacing({}, {stop: 0}) == ({}, "default", ["file value 0 ignored"])
    assert chair_cap.merge_pacing({}, {stop: "98%"}) == ({}, "default", ["file value '98%' ignored"])
    assert chair_cap.merge_pacing({stop: 0.98}, {stop: 98}) == ({stop: 0.98}, "cartridge", ["file value 98 ignored"])


def test_a_declared_stop_that_fails_validation_does_not_shadow_a_valid_file_stop() -> None:
    stop = "weekly_hard_stop_fraction"
    assert chair_cap.merge_pacing({stop: "98%"}, {stop: 0.95}) == ({stop: 0.95}, "file", ["cartridge value '98%' ignored"])
    assert chair_cap.merge_pacing({stop: 98, "hard_stop_fraction": 0.9}, {stop: 0.95}) == (
        {stop: 0.95, "hard_stop_fraction": 0.9}, "file", ["cartridge value 98 ignored"],
    )
    assert chair_cap.merge_pacing({stop: 0}, {stop: 0.95})[1:] == ("file", ["cartridge value 0 ignored"])
    assert chair_cap.merge_pacing({stop: -1}, {stop: 0.95})[1:] == ("file", ["cartridge value -1 ignored"])


def test_drift_compares_the_parsed_stop_and_counts_a_declared_stop_that_fails_validation() -> None:
    stop = "weekly_hard_stop_fraction"
    assert chair_cap.drift({stop: 0.98}, {stop: 0.98}) == []
    assert chair_cap.drift({stop: 1}, {stop: 1.0}) == []
    assert chair_cap.drift({stop: 98}, {stop: 98}) == [stop]
    assert chair_cap.drift({stop: "98%"}, {stop: "98%"}) == [stop]
    assert chair_cap.drift({stop: 98}, {stop: 0.93}) == [stop]


def test_pacing_notes_one_literal_call_per_rule() -> None:
    stop = "weekly_hard_stop_fraction"
    assert chair_cap.pacing_notes({stop: 0.98}, {stop: 0.98}, 0.98) == []
    assert chair_cap.pacing_notes({stop: 0.98}, {}, 0.98) == []
    assert chair_cap.pacing_notes({stop: 0.98}, {stop: 0.93}, 0.98) == [
        "weekly_hard_stop_fraction: cartridge 0.98 wins over policy.pacing.json 0.93",
    ]
    assert chair_cap.pacing_notes({}, {stop: 0.98}, 0.98) == [
        "weekly_hard_stop_fraction 0.98 comes from policy.pacing.json alone, the cartridge does not declare it",
    ]
    assert chair_cap.pacing_notes({stop: "98%"}, {}, 0.93) == [
        "weekly_hard_stop_fraction '98%' in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93",
    ]
    assert chair_cap.pacing_notes({stop: 98}, {}, 0.93) == [
        "weekly_hard_stop_fraction 98 in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93",
    ]
    assert chair_cap.pacing_notes({stop: None}, {}, 0.93) == [
        "weekly_hard_stop_fraction None in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93",
    ]
    assert chair_cap.pacing_notes({}, {stop: 98}, 0.93) == [
        "weekly_hard_stop_fraction 98 in policy.pacing.json is not a fraction in (0, 1], so the verdict enforces 0.93",
    ]
    assert chair_cap.pacing_notes({stop: -1}, {stop: 0}, 0.93) == [
        "weekly_hard_stop_fraction -1 in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93",
        "weekly_hard_stop_fraction 0 in policy.pacing.json is not a fraction in (0, 1], so the verdict enforces 0.93",
    ]
    assert chair_cap.pacing_notes({stop: "98%"}, {stop: 0.95}, 0.95) == [
        "weekly_hard_stop_fraction '98%' in the cartridge is not a fraction in (0, 1], "
        "so the verdict enforces the file's 0.95 and not the default",
    ]


def test_cartridge_value_with_no_file_resolves_and_writes_nothing(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", WEEKLY_98)
    assert _resolved_pacing_policy(runs, _profile(cartridges)).weekly_hard_stop_fraction == 0.98
    assert not runs.exists()


def test_stale_file_disagreeing_with_the_cartridge_loses_and_is_left_as_it_was(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", WEEKLY_98)
    path = _write_file(runs, {"weekly_hard_stop_fraction": 0.93, "max_in_flight": 2})
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert _resolved_pacing_policy(runs, _profile(cartridges)).weekly_hard_stop_fraction == 0.98
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_a_value_removed_from_the_cartridge_falls_back_to_the_file_then_the_default(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy:\n  dispatch:\n    max_in_flight: 2\n")
    assert _resolved_pacing_policy(runs, _profile(cartridges)).weekly_hard_stop_fraction == 0.93
    _write_file(runs, {"weekly_hard_stop_fraction": 0.95})
    assert _resolved_pacing_policy(runs, _profile(cartridges)).weekly_hard_stop_fraction == 0.95
    declared = chair_capacity.declared_pacing(_profile(cartridges))
    assert chair_cap.merge_pacing(declared, chair_capacity.pacing_file(runs))[1:] == ("file", [])


def test_a_malformed_cartridge_value_falls_back_to_the_default_and_does_not_raise(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy:\n  pacing:\n    weekly_hard_stop_fraction: '98%'\n    hard_stop_fraction: [1]\n")
    policy = _resolved_pacing_policy(runs, _profile(cartridges))
    assert (policy.weekly_hard_stop_fraction, policy.hard_stop_fraction) == (
        DEFAULT.weekly_hard_stop_fraction, DEFAULT.hard_stop_fraction,
    )


def test_extends_chain_resolves_a_parent_value_and_the_team_key_wins(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "base", "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n    hard_stop_fraction: 0.9\n")
    _cartridge(cartridges, "team", "extends: [base]\npolicy:\n  pacing:\n    hard_stop_fraction: 0.8\n")
    policy = _resolved_pacing_policy(runs, _profile(cartridges))
    assert (policy.weekly_hard_stop_fraction, policy.hard_stop_fraction) == (0.98, 0.8)
    assert chair_cap.merge_pacing(chair_capacity.declared_pacing(_profile(cartridges)), {})[1:] == ("cartridge", [])


def test_malformed_cartridge_falls_back_to_the_file(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", "policy: [unclosed")
    _write_file(runs, {"weekly_hard_stop_fraction": 0.93})
    assert _resolved_pacing_policy(runs, _profile(cartridges)).weekly_hard_stop_fraction == 0.93


def test_a_profile_without_a_team_declares_nothing_and_the_file_alone_is_read(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    assert chair_capacity.pacing_file(runs) == {}
    assert chair_capacity.declared_pacing({}) == {}
    assert _resolved_pacing_policy(runs, {}) == DEFAULT
    assert not runs.exists()
    _write_file(runs, {"weekly_hard_stop_fraction": 0.93})
    assert chair_capacity.pacing_file(runs) == {"weekly_hard_stop_fraction": 0.93}
    assert _resolved_pacing_policy(runs, {}).weekly_hard_stop_fraction == 0.93


def test_the_chair_run_deps_policy_uses_the_cartridge_with_no_file(tmp_path: Path) -> None:
    """The chair's own verdict, built by the real `_chair_run_deps`: it fails when `profile` is not passed through."""
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", WEEKLY_98)
    runs.mkdir()
    deps = cli_chair._chair_run_deps(
        runs, _profile(cartridges), "chair", 1, "h", True, print, tmp_path / "profile.yaml", "files",
    )
    assert deps.facts_deps.policy().weekly_hard_stop_fraction == 0.98
    assert not (runs / "policy.pacing.json").exists()


def test_the_dash_feed_reads_the_cartridge_weekly_stop_with_no_file(tmp_path: Path, monkeypatch) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", WEEKLY_98)
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"team: team\ncartridges_dir: {cartridges}\n", encoding="utf-8")
    monkeypatch.setenv("AGENT_TOOLS_PROFILE", str(profile))
    assert dash_feed_sections._hard_stop_fraction(runs) == 0.98
    assert dash_feed_sections._pacing_policy(runs).weekly_hard_stop_fraction == 0.98
    assert not runs.exists()


def test_pacing_from_builds_a_policy_from_literals_and_keeps_defaults_for_the_rest() -> None:
    policy = pacing_from({"weekly_hard_stop_fraction": 0.98, "hard_stop_fraction": "bad"})
    assert policy.weekly_hard_stop_fraction == 0.98
    assert policy.hard_stop_fraction == DEFAULT.hard_stop_fraction
    assert pacing_from({}) == DEFAULT


def test_resolve_pacing_reads_the_cartridge_and_the_file_once_and_names_the_source(tmp_path: Path) -> None:
    cartridges, runs = tmp_path / "cartridges", tmp_path / "runs"
    _cartridge(cartridges, "team", WEEKLY_98)
    _write_file(runs, {"weekly_hard_stop_fraction": 0.93})
    read = resolve_pacing(runs, _profile(cartridges))
    assert (read.policy.weekly_hard_stop_fraction, read.source, read.ignored) == (0.98, "cartridge", [])
    assert read.declared == {"weekly_hard_stop_fraction": 0.98}
    assert read.file == {"weekly_hard_stop_fraction": 0.93}
    none = resolve_pacing(runs, None)
    assert (none.policy.weekly_hard_stop_fraction, none.source, none.declared) == (0.93, "file", {})
