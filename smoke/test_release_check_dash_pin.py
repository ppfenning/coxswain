"""`devtools release-check` reads the dash Cargo version at the manifest pin, run as the real command.

A temp coxswain checkout and a temp dash git repository stand in for the host's two checkouts. Other checks
find drift in the bare umbrella, so only the `versions` rows are asserted.
"""

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PIN = "v2026.12.2"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True,
    )


def _dash_repo(tmp_path: Path, *, tag_pin: bool, working_version: str, pinned_version: str = "2026.12.2") -> Path:
    dash = tmp_path / "dash"
    dash.mkdir()
    _git(dash, "init", "-q")
    cargo = dash / "Cargo.toml"
    cargo.write_text(f'[package]\nname = "dash"\nversion = "{pinned_version}"\n')
    _git(dash, "add", "Cargo.toml")
    _git(dash, "commit", "-q", "-m", "release")
    if tag_pin:
        _git(dash, "tag", PIN)
    cargo.write_text(f'[package]\nname = "dash"\nversion = "{working_version}"\n')
    return dash


def _release_check(tmp_path: Path, dash: Path, *flags: str) -> subprocess.CompletedProcess:
    umbrella = tmp_path / "coxswain"
    umbrella.mkdir()
    manifest = umbrella / "manifest.toml"
    manifest.write_text(f'[coxswain]\nversion = "2026.12.2"\n\n[components.dash]\ntag = "{PIN}"\n')
    return subprocess.run(
        [sys.executable, "-m", "devtools", "release-check", "--manifest", str(manifest),
         "--root", str(tmp_path), "--checkout", f"dash={dash}", *flags],
        cwd=REPO, capture_output=True, text=True, timeout=300,
    )


def test_the_dash_cargo_is_compared_at_the_pin_whatever_the_working_tree_holds(tmp_path):
    for index, working in enumerate(["2026.12.1", "2026.12.2", "2026.12.3"]):
        root = tmp_path / str(index)
        root.mkdir()
        done = _release_check(root, _dash_repo(root, tag_pin=True, working_version=working), "--json")
        out = json.loads(done.stdout)
        assert [d for d in out["drifts"] if d["check"] == "versions"] == [], (working, done.stdout, done.stderr)
        assert out["skipped"] == [], (working, done.stdout)


def test_a_dash_cargo_at_the_pin_that_disagrees_with_the_manifest_is_a_versions_drift(tmp_path):
    dash = _dash_repo(tmp_path, tag_pin=True, working_version="2026.12.2", pinned_version="2026.12.1")
    done = _release_check(tmp_path, dash, "--json")
    drifts = [d for d in json.loads(done.stdout)["drifts"] if d["check"] == "versions"]
    assert len(drifts) == 1, done.stdout + done.stderr
    assert "is 2026.12.1, manifest wants 2026.12.2" in drifts[0]["correction"]


def test_a_pin_missing_from_the_dash_checkout_prints_a_skipped_line_and_no_versions_drift(tmp_path):
    dash = _dash_repo(tmp_path, tag_pin=False, working_version="2026.12.1")
    text = _release_check(tmp_path, dash)
    assert f"skipped: dash: tag {PIN} is not in the host checkout" in text.stdout.splitlines(), text.stdout + text.stderr
    assert "versions:" not in text.stdout
