from __future__ import annotations

from graphs.delivery.implied_surfaces import complete_surfaces, implied_by, implied_paths

CLI = "src/tools/agent_tools/cli.py"
README = "src/tools/README.md"
REPO = frozenset({CLI, README, "smoke/timings.json", "smoke/test_a.py"})


def test_a_new_cli_module_adds_the_registry_and_the_readme() -> None:
    out = complete_surfaces(["src/tools/agent_tools/cli_foo.py (new)"], REPO)
    assert out == ["src/tools/agent_tools/cli_foo.py (new)", CLI, README]


def test_a_new_smoke_file_adds_timings_without_a_marker() -> None:
    assert complete_surfaces(["smoke/test_foo.py (new)"], REPO) == ["smoke/test_foo.py (new)", "smoke/timings.json"]


def test_a_new_marker_on_the_existing_timings_file_is_dropped() -> None:
    out = complete_surfaces(["smoke/test_foo.py (new)", "smoke/timings.json (new)"], REPO)
    assert out == ["smoke/test_foo.py (new)", "smoke/timings.json"]


def test_the_marker_stays_when_the_timings_file_is_not_in_the_repository() -> None:
    assert complete_surfaces(["smoke/timings.json (new)"], frozenset({CLI})) == ["smoke/timings.json (new)"]


def test_a_listed_registry_and_readme_are_not_added_twice() -> None:
    surfaces = ["src/tools/agent_tools/cli_foo.py (new)", README, CLI]
    assert complete_surfaces(surfaces, REPO) == surfaces


def test_a_listed_timings_file_is_not_added_twice() -> None:
    surfaces = ["smoke/test_foo.py (new)", "smoke/timings.json"]
    assert complete_surfaces(surfaces, REPO) == surfaces


def test_surfaces_that_imply_nothing_come_back_equal() -> None:
    surfaces = ["src/graphs/graphs/delivery/a.py (new)", "smoke/test_a.py", "src/tools/agent_tools/cli_old.py"]
    assert complete_surfaces(surfaces, REPO) == surfaces


def test_two_new_cli_modules_add_each_path_once() -> None:
    out = complete_surfaces(["src/tools/agent_tools/cli_a.py (new)", "src/tools/agent_tools/cli_b.py (new)"], REPO)
    assert out[2:] == [CLI, README]


def test_implied_paths_of_a_new_cli_module_are_the_registry_and_the_readme() -> None:
    assert implied_paths(["src/tools/agent_tools/cli_foo.py (new)"]) == [CLI, README]


def test_implied_paths_are_empty_for_a_smoke_file_an_old_cli_module_and_nothing() -> None:
    assert implied_paths(["smoke/test_foo.py (new)", "src/tools/agent_tools/cli_foo.py"]) == []
    assert implied_paths([]) == []


def test_implied_by_names_the_new_surface_behind_each_path() -> None:
    pairs = implied_by(["smoke/test_foo.py (new)", "src/tools/agent_tools/cli_foo.py (new)"])
    assert pairs == [
        ("smoke/timings.json", "smoke/test_foo.py"),
        (CLI, "src/tools/agent_tools/cli_foo.py"),
        (README, "src/tools/agent_tools/cli_foo.py"),
    ]
