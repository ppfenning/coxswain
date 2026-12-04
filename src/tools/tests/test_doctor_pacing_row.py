"""The doctor's `pacing policy` row warns when policy.pacing.json is not the cartridge's pacing, and never fails the doctor."""

import json

import pytest
from test_doctor_cli import _good_setup

from agent_tools import claude_token, doctor
from agent_tools.cli import main

CARTRIDGE = "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("COXSWAIN_HOME", raising=False)
    monkeypatch.delenv(claude_token.TOKEN_ENV, raising=False)
    claude_token.write_token(claude_token.token_path(str(tmp_path / "home")), "sk-ant-oat01-test")


def test_no_cartridge_pacing_is_an_ok_row_saying_it_declares_none():
    for declared in (None, {}):
        row = doctor.pacing_policy_row(declared, {"weekly_hard_stop_fraction": 0.93})
        assert row["check"] == "pacing policy" and row["ok"] is True and "warn" not in row
        assert "declares no pacing policy" in row["detail"]


def test_a_file_holding_every_declared_value_is_ok_and_names_the_file():
    row = doctor.pacing_policy_row({"weekly_hard_stop_fraction": 0.98}, {"weekly_hard_stop_fraction": 0.98, "max_in_flight": 2})
    assert row["ok"] is True and "warn" not in row
    assert "policy.pacing.json matches" in row["detail"]


def test_a_missing_file_warns_naming_the_key_and_file_absent():
    row = doctor.pacing_policy_row({"weekly_hard_stop_fraction": 0.98}, None)
    assert row["ok"] is True and row["warn"] is True
    assert "weekly_hard_stop_fraction cartridge 0.98, file absent" in row["detail"]
    assert doctor.exit_code([row]) == 0


def test_a_differing_value_warns_naming_both_values():
    row = doctor.pacing_policy_row({"weekly_hard_stop_fraction": 0.98}, {"weekly_hard_stop_fraction": 0.93})
    assert row["warn"] is True
    assert "weekly_hard_stop_fraction cartridge 0.98, file 0.93" in row["detail"]


def test_each_differing_or_missing_key_is_named_and_a_matching_one_is_not():
    declared = {"weekly_hard_stop_fraction": 0.98, "hard_stop_fraction": 0.9, "min_headroom_usd": 5}
    row = doctor.pacing_policy_row(declared, {"weekly_hard_stop_fraction": 0.93, "hard_stop_fraction": 0.9})
    assert "weekly_hard_stop_fraction cartridge 0.98, file 0.93" in row["detail"]
    assert "min_headroom_usd cartridge 5, file absent" in row["detail"]
    assert "hard_stop_fraction cartridge 0.9," not in row["detail"]


def _pacing_row(tmp_path, monkeypatch, capsys, file_body):
    profile, cartridges_dir, *_ = _good_setup(tmp_path, monkeypatch)
    (cartridges_dir / "acme").mkdir()
    (cartridges_dir / "acme" / "cartridge.yaml").write_text(CARTRIDGE, encoding="utf-8")
    if file_body is not None:
        (tmp_path / "workspace" / "runs" / "policy.pacing.json").write_text(json.dumps(file_body), encoding="utf-8")
    rc = main(["setup", "doctor", "--profile", str(profile), "--json"])
    rows = {r["check"]: r for r in json.loads(capsys.readouterr().out)["rows"]}
    return rc, rows["pacing policy"]


def test_the_doctor_warns_without_a_file_and_still_exits_zero(tmp_path, monkeypatch, capsys):
    rc, row = _pacing_row(tmp_path, monkeypatch, capsys, None)
    assert rc == 0
    assert row["warn"] is True and "weekly_hard_stop_fraction cartridge 0.98, file absent" in row["detail"]


def test_the_doctor_names_both_values_for_a_stale_file(tmp_path, monkeypatch, capsys):
    rc, row = _pacing_row(tmp_path, monkeypatch, capsys, {"weekly_hard_stop_fraction": 0.93})
    assert rc == 0
    assert "weekly_hard_stop_fraction cartridge 0.98, file 0.93" in row["detail"]


def test_the_doctor_row_is_ok_for_a_matching_file(tmp_path, monkeypatch, capsys):
    rc, row = _pacing_row(tmp_path, monkeypatch, capsys, {"weekly_hard_stop_fraction": 0.98})
    assert rc == 0
    assert row["ok"] is True and "warn" not in row
