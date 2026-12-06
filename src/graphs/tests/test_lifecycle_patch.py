

def test_the_smoke_timings_map_goes_with_a_new_smoke_test_and_is_never_outside_the_surfaces():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    touched = ["src/app.py", "smoke/test_app.py", "smoke/timings.json", "src/elsewhere.py"]
    assert _files_outside_surfaces(touched, ["src/app.py"]) == ["src/elsewhere.py"]


def test_a_conftest_is_outside_the_surfaces_unless_named():
    from graphs.delivery.lifecycle_patch import _files_outside_surfaces

    touched = ["smoke/conftest.py", "smoke/test_app.py", "src/app.py"]
    assert _files_outside_surfaces(touched, ["src/app.py"]) == ["smoke/conftest.py"]
    assert _files_outside_surfaces(touched, ["src/app.py", "smoke/conftest.py"]) == []
