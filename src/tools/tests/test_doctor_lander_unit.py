"""The doctor's `lander unit` row and its edge facts gathering."""

from __future__ import annotations

from pathlib import Path

from agent_tools import cli_doctor, doctor


def test_neither_file_present_passes_as_not_installed():
    for platform in ("linux", "darwin"):
        row = doctor.lander_unit_row({"lander_unit": {"platform": platform, "own_exists": False, "other_exists": False}})
        assert row == {"check": "lander unit", "ok": True, "detail": "not installed"}


def test_own_file_present_passes_naming_the_service_file():
    for platform, filename in (("linux", "coxswain-lander.service"), ("darwin", "coxswain-lander.plist")):
        for other_exists in (False, True):
            row = doctor.lander_unit_row(
                {"lander_unit": {"platform": platform, "own_exists": True, "other_exists": other_exists}}
            )
            assert row == {"check": "lander unit", "ok": True, "detail": f"{filename} installed"}


def test_only_other_platform_file_present_fails_naming_file_and_install_command():
    cases = (
        ("darwin", "coxswain-lander.service"),
        ("linux", "coxswain-lander.plist"),
    )
    for platform, wrong_file in cases:
        row = doctor.lander_unit_row({"lander_unit": {"platform": platform, "own_exists": False, "other_exists": True}})
        assert row["check"] == "lander unit"
        assert row["ok"] is False
        assert wrong_file in row["detail"]
        assert f"does nothing on {platform}" in row["detail"]
        assert "cox lander service --install" in row["detail"]


def test_ungathered_passes_without_failing():
    assert doctor.lander_unit_row({}) == {"check": "lander unit", "ok": True, "detail": "not gathered"}


def test_row_sits_after_chair_unit_path_and_is_advisory():
    rows = doctor.checks({"lander_unit": {"platform": "darwin", "own_exists": False, "other_exists": True}})
    names = [r["check"] for r in rows]
    assert names[names.index("chair unit PATH") + 1] == "lander unit"
    row = next(r for r in rows if r["check"] == "lander unit")
    assert doctor.row_tier(row) == "advisory"
    assert "lander unit" not in doctor.UPGRADE_REQUIRED_CHECKS
    assert "lander unit" not in doctor.UPGRADE_EXPECTED_CHECKS


def test_gathered_facts_report_own_and_other_existence(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    plist = tmp_path / "Library/LaunchAgents/coxswain-lander.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>", encoding="utf-8")

    assert cli_doctor._lander_unit_facts({"service_platform": "darwin"}) == {
        "lander_unit": {"platform": "darwin", "own_exists": True, "other_exists": False},
    }
    assert cli_doctor._lander_unit_facts({"service_platform": "linux"}) == {
        "lander_unit": {"platform": "linux", "own_exists": False, "other_exists": True},
    }
