"""An initiative's `kind:` picks its target branch from the team cartridge's `landing_areas.base_by_kind`.

The cartridge is a real file under the profile's `cartridges_dir`, resolved by the command's own cartridge reader: no
seam of the command is replaced here, unlike the target-branch tests beside this file, whose profiles name no cartridge.
"""

from test_cli_epic_target_branch import _initiative, _store

from agent_tools import cli


def _kind_profile(tmp_path):
    """A profile whose team cartridge maps the kind `hotfix` to `main`; the repo default stays what the repo says."""
    (tmp_path / "cartridges" / "acme").mkdir(parents=True)
    (tmp_path / "cartridges" / "acme" / "cartridge.yaml").write_text("team: acme\nlanding_areas:\n  base_by_kind:\n    hotfix: main\n")
    return {"team": "acme", "cartridges_dir": str(tmp_path / "cartridges")}


def test_a_hotfix_initiative_resolves_to_main_and_an_initiative_with_no_kind_keeps_the_default(tmp_path):
    profile = _kind_profile(tmp_path)
    assert cli._initiative_target_branch(profile, None, _store(tmp_path, _initiative(kind="hotfix")), "x") == ("main", None)
    assert cli._initiative_target_branch(profile, None, _store(tmp_path / "f", _initiative(kind="feature")), "x") == (None, None)
    assert cli._initiative_target_branch(profile, None, _store(tmp_path / "n"), "x") == (None, None)


def test_an_initiatives_own_target_branch_beats_its_kind(tmp_path):
    profile = _kind_profile(tmp_path)
    ws = _store(tmp_path, _initiative(kind="hotfix", target_branch="release"))
    assert cli._initiative_target_branch(profile, None, ws, "x") == ("release", None)


def test_a_non_string_kind_is_ignored_with_one_note(tmp_path, capsys):
    profile = _kind_profile(tmp_path)
    assert cli._initiative_target_branch(profile, None, _store(tmp_path, _initiative(kind="[a, b]")), "x") == (None, None)
    assert capsys.readouterr().err.count("kind: is not a string") == 1
