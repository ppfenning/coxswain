from __future__ import annotations

import yaml

from agent_tools import cli
from tests.comment_helpers import _comments, _edits, write_team_cartridge

CARTRIDGE = (
    "# Team cartridge for example-team.\n"
    "name: example-team\n"
    "policy:\n"
    "  dispatch:\n"
    "    # Cap on lanes in flight.\n"
    "    max_in_flight: 2  # keep small\n"
    "    local_lanes: any\n"
    "  budget:\n"
    "    daily: 5\n"
    "other: kept\n"
    "tags:\n"
    "  - a\n"
    "  - b\n"
)


def _set(profile, key, value) -> int:
    return cli.main(["settings", "set", "cartridge", key, value, "--profile", str(profile)])


def test_set_changes_one_line_and_keeps_comments_and_other_keys(tmp_path, capsys):
    profile, cartridge = write_team_cartridge(tmp_path, CARTRIDGE)
    assert _set(profile, "policy.dispatch.local_lanes", "decompose") == 0
    capsys.readouterr()
    text = cartridge.read_text(encoding="utf-8")
    assert _edits(CARTRIDGE, text) == [("replace", ["    local_lanes: any"], ["    local_lanes: decompose"])]
    assert _comments(text) == _comments(CARTRIDGE)
    expected = yaml.safe_load(CARTRIDGE)
    expected["policy"]["dispatch"]["local_lanes"] = "decompose"
    assert yaml.safe_load(text) == expected


def test_set_of_an_absent_key_keeps_every_original_line(tmp_path, capsys):
    before = CARTRIDGE.replace("    local_lanes: any\n", "")
    profile, cartridge = write_team_cartridge(tmp_path, before)
    assert _set(profile, "policy.dispatch.local_lanes", "decompose") == 0
    capsys.readouterr()
    text = cartridge.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert [line for line in lines if line in before.splitlines()] == before.splitlines()
    assert "    local_lanes: decompose" in lines
    expected = yaml.safe_load(before)
    expected["policy"]["dispatch"]["local_lanes"] = "decompose"
    assert yaml.safe_load(text) == expected
