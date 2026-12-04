"""`cox route chair status` names the weekly stop and the layer that set it, with or without a chair record."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_tools.cli import main
from agent_tools.cli_leader import weekly_stop_text


def _cartridge(cartridges_dir: Path, fraction: float | None) -> None:
    body = "" if fraction is None else f"policy:\n  pacing:\n    weekly_hard_stop_fraction: {fraction}\n"
    (cartridges_dir / "team").mkdir(parents=True)
    (cartridges_dir / "team" / "cartridge.yaml").write_text(body or "name: team\n", encoding="utf-8")


def _setup(tmp_path: Path, *, cartridge: float | None = None, file: float | None = None) -> Path:
    """A profile whose workspace is under tmp_path, with the cartridge and the pacing file as asked."""
    cartridges = tmp_path / "cartridges"
    _cartridge(cartridges, cartridge)
    runs = tmp_path / "runs"
    runs.mkdir()
    if file is not None:
        (runs / "policy.pacing.json").write_text(json.dumps({"weekly_hard_stop_fraction": file}), encoding="utf-8")
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"workspace_dir: {tmp_path}\ncartridges_dir: {cartridges}\nteam: team\n", encoding="utf-8")
    return profile


def _status(profile: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    assert main(["route", "chair", "status", "--profile", str(profile), *flags]) == 0
    return capsys.readouterr().out


@pytest.mark.parametrize(
    ("fraction", "source", "text"),
    [(0.98, "cartridge", "weekly stop 98% from cartridge"), (0.95, "file", "weekly stop 95% from file"),
     (0.93, "default", "weekly stop 93% from default")],
)
def test_the_weekly_stop_text_is_a_percentage_and_its_source(fraction: float, source: str, text: str) -> None:
    assert weekly_stop_text(fraction, source) == text


def test_a_cartridge_declaring_the_stop_with_no_file_says_cartridge(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = _status(_setup(tmp_path, cartridge=0.98), capsys)
    assert out.splitlines() == ["chair: none", "weekly stop 98% from cartridge"]


def test_only_a_pacing_file_says_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _status(_setup(tmp_path, file=0.95), capsys).splitlines()[-1] == "weekly stop 95% from file"


def test_the_cartridge_wins_over_the_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _status(_setup(tmp_path, cartridge=0.98, file=0.95), capsys).splitlines()[-1] == "weekly stop 98% from cartridge"


def test_neither_says_default_and_93(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _status(_setup(tmp_path), capsys).splitlines()[-1] == "weekly stop 93% from default"


def test_the_json_form_carries_the_fraction_and_the_source(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cartridge = json.loads(_status(_setup(tmp_path / "a", cartridge=0.98), capsys, "--json"))
    assert cartridge["weekly_stop"] == {"fraction": 0.98, "source": "cartridge"}
    assert cartridge["state"] == "none"
    default = json.loads(_status(_setup(tmp_path / "b"), capsys, "--json"))
    assert default["weekly_stop"] == {"fraction": 0.93, "source": "default"}
