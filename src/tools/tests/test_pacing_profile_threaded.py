"""The console header and the usage assessment read the team cartridge's pacing, not only policy.pacing.json."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_tools import cli, route, usage_window
from agent_tools.cli_usage import _usage_assessment
from agent_tools.cli_views import _console_spend

CARTRIDGE = "policy:\n  pacing:\n    weekly_hard_stop_fraction: 0.98\n"
SPEND = "spend:\n  window_ceiling_usd: 1000\n  weekly_ceiling_usd: 100\n"
DEFAULT_STOP = usage_window.DEFAULT_POLICY.weekly_hard_stop_fraction


def _workspace(tmp_path: Path) -> tuple[Path, dict]:
    """A runs dir holding one spent run and a ccusage cache, plus the profile parsed from a team cartridge."""
    cartridges = tmp_path / "cartridges"
    (cartridges / "team").mkdir(parents=True)
    (cartridges / "team" / "cartridge.yaml").write_text(CARTRIDGE, encoding="utf-8")
    runs = tmp_path / "runs"
    runs.mkdir()
    now = datetime.now(UTC)
    (runs / usage_window._CCUSAGE_CACHE_FILE).write_text(
        json.dumps({"at": now.isoformat(), "blocks": {"blocks": []}}), encoding="utf-8",
    )
    (runs / "run-1.usage.json").write_text(
        json.dumps({"summary": {"cost_usd": 100.0, "started_at": (now - timedelta(hours=1)).isoformat()}}),
        encoding="utf-8",
    )
    profile = route.parse_profile(f"team: team\ncartridges_dir: {cartridges}\n{SPEND}")
    return runs, profile


def test_console_spend_reports_the_cartridge_hard_stop_with_no_pacing_file(tmp_path: Path) -> None:
    runs, profile = _workspace(tmp_path)
    assert not (runs / "policy.pacing.json").exists()
    spend = _console_spend(runs, profile, datetime.now(UTC))
    assert spend["hard_stop"] == 0.98
    assert spend["weekly"] == 1.0


def test_console_spend_without_the_cartridge_keeps_the_default_stop(tmp_path: Path) -> None:
    runs, _ = _workspace(tmp_path)
    assert _console_spend(runs, {}, datetime.now(UTC))["hard_stop"] == DEFAULT_STOP != 0.98


def test_usage_assessment_is_made_against_the_cartridge_stop(tmp_path: Path) -> None:
    runs, profile = _workspace(tmp_path)
    with_profile = _usage_assessment(runs, 1000.0, 100.0, None, None, None, profile=profile)
    without = _usage_assessment(runs, 1000.0, 100.0, None, None, None)
    assert with_profile.verdict == "stop"
    assert "hard stop at 98%" in with_profile.reason
    assert "hard stop at 93%" in without.reason


def test_route_context_json_carries_the_cartridge_stop(tmp_path: Path, capsys) -> None:
    """`route context --json` runs the real command; its `usage` line is the docket's assessment reason."""
    runs, profile = _workspace(tmp_path)
    workspace = runs.parent
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(
        f"team: team\ncartridges_dir: {profile['cartridges_dir']}\nworkspace_dir: {workspace}\n{SPEND}",
        encoding="utf-8",
    )
    assert cli.main(["route", "context", "--json", "--profile", str(profile_path)]) == 0
    assert "hard stop at 98%" in json.loads(capsys.readouterr().out)["usage"]
