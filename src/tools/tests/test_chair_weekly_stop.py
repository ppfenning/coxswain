"""`cox chair status` names the weekly stop's source, and the doctor warns when policy.pacing.json disagrees with the cartridge."""

from __future__ import annotations

import json
from pathlib import Path

from agent_tools import chair_cap, chair_capacity
from agent_tools.chair_status import weekly_stop_line
from agent_tools.cli_chair_units import _qu_weekly_stop_line
from agent_tools.cli_doctor import _doctor_pacing_rows
from agent_tools.cli_usage import _resolved_pacing_policy, resolve_pacing

CARTRIDGE = "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n    hard_stop_fraction: 0.9\n"


def _profile(tmp_path: Path, cartridge: str | None) -> dict[str, object]:
    cartridges = tmp_path / "cartridges"
    if cartridge is not None:
        (cartridges / "team").mkdir(parents=True)
        (cartridges / "team" / "cartridge.yaml").write_text(cartridge, encoding="utf-8")
    return {"cartridges_dir": str(cartridges), "team": "team", "workspace_dir": str(tmp_path / "ws")}


def _file(tmp_path: Path, body: dict[str, object]) -> None:
    (tmp_path / "ws" / "runs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws" / "runs" / "policy.pacing.json").write_text(json.dumps(body), encoding="utf-8")


def test_weekly_stop_line_names_the_value_and_the_source() -> None:
    assert weekly_stop_line(0.98, "cartridge") == "weekly stop: 98% (cartridge)"
    assert weekly_stop_line(0.95, "file") == "weekly stop: 95% (file)"
    assert weekly_stop_line(0.93, "default") == "weekly stop: 93% (default)"
    assert weekly_stop_line(0.93, "default", ["cartridge value '98%' ignored"]) == (
        "weekly stop: 93% (default, cartridge value '98%' ignored)"
    )
    assert weekly_stop_line(0.93, "default", ["cartridge value None ignored", "file value 98 ignored"]) == (
        "weekly stop: 93% (default, cartridge value None ignored, file value 98 ignored)"
    )


def test_drift_lists_differing_and_missing_keys_weekly_stop_first() -> None:
    declared = {"weekly_hard_stop_fraction": 0.98, "hard_stop_fraction": 0.9, "min_headroom_usd": 5}
    assert chair_cap.drift(declared, declared) == []
    in_effect = {"weekly_hard_stop_fraction": 0.93, "hard_stop_fraction": 0.9, "max_in_flight": 2}
    assert chair_cap.drift(declared, in_effect) == ["weekly_hard_stop_fraction", "min_headroom_usd"]
    assert chair_cap.drift({}, in_effect) == []


def test_cartridge_only_pacing_has_the_team_over_its_parents_and_no_file() -> None:
    assert chair_cap.cartridge_only_pacing({"a": 1}, [{"a": 2, "b": 2}, None, {"b": 3, "c": 3}]) == {"a": 1, "b": 2, "c": 3}
    assert chair_cap.cartridge_only_pacing(None, [None]) == {}


def test_status_line_for_a_cartridge_value_with_no_file(tmp_path: Path) -> None:
    line = _qu_weekly_stop_line(tmp_path / "ws" / "runs", _profile(tmp_path, CARTRIDGE))
    assert line == "weekly stop: 98% (cartridge)"


def test_status_line_for_a_file_only_value(tmp_path: Path) -> None:
    _file(tmp_path, {"weekly_hard_stop_fraction": 0.95})
    line = _qu_weekly_stop_line(tmp_path / "ws" / "runs", _profile(tmp_path, "policy:\n  dispatch:\n    max_in_flight: 2\n"))
    assert line == "weekly stop: 95% (file)"


def test_status_line_for_the_default(tmp_path: Path) -> None:
    assert _qu_weekly_stop_line(tmp_path / "ws" / "runs", None) == "weekly stop: 93% (default)"


def test_declared_pacing_reads_the_declared_mapping_or_nothing(tmp_path: Path) -> None:
    assert chair_capacity.declared_pacing(_profile(tmp_path, CARTRIDGE)) == {
        "weekly_hard_stop_fraction": 0.98, "hard_stop_fraction": 0.9,
    }
    assert chair_capacity.declared_pacing({}) == {}


def test_status_line_for_a_malformed_value_names_the_default_the_verdict_enforces(tmp_path: Path) -> None:
    profile = _profile(tmp_path, "policy:\n  pacing:\n    weekly_hard_stop_fraction: '98%'\n")
    assert _qu_weekly_stop_line(tmp_path / "ws" / "runs", profile) == "weekly stop: 93% (default, cartridge value '98%' ignored)"
    assert _resolved_pacing_policy(tmp_path / "ws" / "runs", profile).weekly_hard_stop_fraction == 0.93


def test_status_line_and_doctor_agree_on_a_null_cartridge_stop(tmp_path: Path) -> None:
    profile = _profile(tmp_path, "policy:\n  pacing:\n    weekly_hard_stop_fraction: ~\n")
    assert _qu_weekly_stop_line(tmp_path / "ws" / "runs", profile) == "weekly stop: 93% (default, cartridge value None ignored)"
    (row,) = _doctor_pacing_rows(profile)
    assert row["warn"] is True and "None in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93" in row["detail"]


def test_status_line_and_doctor_agree_on_a_file_stop_outside_the_range(tmp_path: Path) -> None:
    _file(tmp_path, {"weekly_hard_stop_fraction": 98})
    profile = _profile(tmp_path, "policy:\n  dispatch:\n    max_in_flight: 2\n")
    assert _qu_weekly_stop_line(tmp_path / "ws" / "runs", profile) == "weekly stop: 93% (default, file value 98 ignored)"
    (row,) = _doctor_pacing_rows(profile)
    assert row["warn"] is True and "98 in policy.pacing.json is not a fraction in (0, 1], so the verdict enforces 0.93" in row["detail"]


def test_doctor_warns_when_the_cartridge_weekly_stop_does_not_parse(tmp_path: Path) -> None:
    (row,) = _doctor_pacing_rows(_profile(tmp_path, "policy:\n  pacing:\n    weekly_hard_stop_fraction: '98%'\n"))
    assert row["ok"] is True and row["warn"] is True
    assert "'98%' in the cartridge is not a fraction in (0, 1], so the verdict enforces 0.93" in row["detail"]


def test_doctor_warns_on_a_stale_file_that_disagrees_with_the_cartridge(tmp_path: Path) -> None:
    _file(tmp_path, {"weekly_hard_stop_fraction": 0.93, "hard_stop_fraction": 0.9})
    (row,) = _doctor_pacing_rows(_profile(tmp_path, CARTRIDGE))
    assert row["ok"] is True and row["warn"] is True
    assert "weekly_hard_stop_fraction: cartridge 0.98 wins over policy.pacing.json 0.93" in row["detail"]


def test_doctor_warns_when_the_file_alone_holds_the_weekly_stop(tmp_path: Path) -> None:
    _file(tmp_path, {"weekly_hard_stop_fraction": 0.98})
    (row,) = _doctor_pacing_rows(_profile(tmp_path, "policy:\n  dispatch:\n    max_in_flight: 2\n"))
    assert row["ok"] is True and row["warn"] is True
    assert "0.98 comes from policy.pacing.json alone" in row["detail"]


def test_doctor_is_quiet_for_a_cartridge_value_with_no_file_or_a_matching_file(tmp_path: Path) -> None:
    profile = _profile(tmp_path, CARTRIDGE)
    (row,) = _doctor_pacing_rows(profile)
    assert row["ok"] is True and "warn" not in row
    _file(tmp_path, {"weekly_hard_stop_fraction": 0.98, "hard_stop_fraction": 0.9, "max_in_flight": 2})
    (row,) = _doctor_pacing_rows(profile)
    assert row["ok"] is True and "warn" not in row


def test_doctor_is_silent_without_a_declared_policy_or_a_profile(tmp_path: Path) -> None:
    assert _doctor_pacing_rows(_profile(tmp_path / "other", "policy:\n  dispatch:\n    max_in_flight: 2\n")) == []
    assert _doctor_pacing_rows(None) == []


def test_status_line_and_doctor_row_agree_on_a_stale_file(tmp_path: Path) -> None:
    profile = _profile(tmp_path, CARTRIDGE)
    _file(tmp_path, {"weekly_hard_stop_fraction": 0.93})
    runs = tmp_path / "ws" / "runs"
    read = resolve_pacing(runs, profile)
    assert _qu_weekly_stop_line(runs, profile) == weekly_stop_line(read.policy.weekly_hard_stop_fraction, read.source, read.ignored)
    (row,) = _doctor_pacing_rows(profile)
    assert read.source == "cartridge" and "cartridge 0.98 wins over policy.pacing.json 0.93" in row["detail"]
