from __future__ import annotations

from graphs.delivery.implied_surfaces import complete_surfaces, split_implied

CLI = "src/tools/agent_tools/cli.py"
README = "src/tools/README.md"
NEW_CLI = "src/tools/agent_tools/cli_foo.py (new)"
REPO = frozenset({CLI, README, "smoke/timings.json", "smoke/test_a.py"})


def test_a_new_cli_module_adds_the_registry_and_the_readme() -> None:
    out, notes = complete_surfaces([NEW_CLI], REPO)
    assert out == [NEW_CLI, CLI, README]
    assert notes[1] == f"added to surfaces: {README} (implied by src/tools/agent_tools/cli_foo.py, which is a new surface)"


def test_a_new_smoke_file_adds_timings_without_a_marker() -> None:
    out, _ = complete_surfaces(["smoke/test_foo.py (new)"], REPO)
    assert out == ["smoke/test_foo.py (new)", "smoke/timings.json"]


def test_a_new_marker_on_the_existing_timings_file_is_dropped_and_noted() -> None:
    out, notes = complete_surfaces(["smoke/test_foo.py (new)", "smoke/timings.json (new)"], REPO)
    assert out == ["smoke/test_foo.py (new)", "smoke/timings.json"]
    assert notes == ["smoke/timings.json: exists in the repository, so its (new) marker was dropped"]


def test_the_marker_stays_when_the_timings_file_is_not_in_the_repository() -> None:
    assert complete_surfaces(["smoke/timings.json (new)"], frozenset({CLI})) == (["smoke/timings.json (new)"], [])


def test_implied_paths_already_listed_are_not_added_twice() -> None:
    surfaces = [NEW_CLI, README, CLI, "smoke/test_foo.py (new)", "smoke/timings.json"]
    assert complete_surfaces(surfaces, REPO) == (surfaces, [])


def test_a_build_touching_only_the_implied_registry_and_readme_has_nothing_outside() -> None:
    assert split_implied([CLI, README], [NEW_CLI]) == ([], [CLI, README])


def test_an_unrelated_extra_file_stays_outside_beside_the_implied_registry() -> None:
    assert split_implied([CLI, "src/other.py"], [NEW_CLI]) == (["src/other.py"], [CLI])


def test_the_registry_is_not_implied_without_a_new_cli_module() -> None:
    assert split_implied([CLI], ["src/tools/agent_tools/cli_foo.py", "smoke/test_foo.py (new)"]) == ([CLI], [])
