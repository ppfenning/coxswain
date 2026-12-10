

def test_the_smoke_timings_map_goes_with_a_new_smoke_test_and_is_never_outside_the_surfaces():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    touched = ["src/app.py", "smoke/test_app.py", "smoke/timings.json", "src/elsewhere.py"]
    assert _files_outside_surfaces(touched, ["src/app.py"]) == ["src/elsewhere.py"]


def test_a_conftest_is_outside_the_surfaces_unless_named():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    touched = ["smoke/conftest.py", "smoke/test_app.py", "src/app.py"]
    assert _files_outside_surfaces(touched, ["src/app.py"]) == ["smoke/conftest.py"]
    assert _files_outside_surfaces(touched, ["src/app.py", "smoke/conftest.py"]) == []


def test_a_conftest_beside_a_listed_test_file_is_inside_the_surfaces():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    surfaces = ["src/graphs/tests/test_x.py"]
    assert _files_outside_surfaces(["src/graphs/tests/conftest.py"], surfaces) == []


def test_a_conftest_above_a_surface_or_at_the_root_is_inside_the_surfaces():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    surfaces = ["src/graphs/tests/test_x.py"]
    assert _files_outside_surfaces(["src/graphs/conftest.py"], surfaces) == []
    assert _files_outside_surfaces(["conftest.py"], surfaces) == []


def test_a_conftest_in_an_unrelated_directory_stays_outside():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    surfaces = ["src/graphs/tests/test_x.py"]
    assert _files_outside_surfaces(["src/tools/tests/conftest.py"], surfaces) == ["src/tools/tests/conftest.py"]
    assert _files_outside_surfaces(["src/graph/conftest.py"], surfaces) == ["src/graph/conftest.py"]


def test_a_non_conftest_file_outside_the_surfaces_is_still_reported_beside_a_conftest():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    touched = ["src/graphs/tests/conftest.py", "src/graphs/other.py"]
    assert _files_outside_surfaces(touched, ["src/graphs/tests/test_x.py"]) == ["src/graphs/other.py"]


def test_a_surface_ending_in_a_slash_is_a_directory_for_the_conftest_rule():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    touched = ["src/graphs/tests/conftest.py", "src/graphs/conftest.py", "src/tools/conftest.py"]
    assert _files_outside_surfaces(touched, ["src/graphs/tests/"]) == ["src/tools/conftest.py"]


def test_a_new_marker_on_a_surface_still_anchors_the_conftest_rule():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    surfaces = ["src/graphs/tests/test_x.py (new)"]
    assert _files_outside_surfaces(["src/graphs/tests/conftest.py"], surfaces) == []


def test_support_files_inside_returns_only_the_conftest_paths_it_counts():
    from graphs.delivery.lifecycle_patch import _support_files_inside

    touched = ["src/graphs/tests/conftest.py", "src/graphs/other.py", "src/tools/conftest.py", "conftest.py"]
    assert _support_files_inside(touched, ["src/graphs/tests/test_x.py"]) == [
        "src/graphs/tests/conftest.py",
        "conftest.py",
    ]
    assert _support_files_inside(touched, []) == []
