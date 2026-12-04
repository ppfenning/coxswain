from __future__ import annotations

import pytest

from graphs.delivery.pytest_marks import only_marked, unmarked_tests

HEAD = "import pytest\n"


@pytest.mark.parametrize(
    "source, expected",
    [
        (HEAD + "pytestmark = pytest.mark.forge\n\n\nclass TestA:\n    def test_a(self): ...\n", True),
        (HEAD + "@pytest.mark.forge\nclass TestA:\n    def test_a(self): ...\n", True),
        (HEAD + "class TestA:\n    pytestmark = [pytest.mark.forge]\n\n    def test_a(self): ...\n", True),
        (HEAD + "class TestA:\n    @pytest.mark.forge\n    def test_a(self): ...\n", True),
        (HEAD + "class TestA:\n    @pytest.mark.forge\n    def test_a(self): ...\n\n    def test_b(self): ...\n", False),
        (HEAD + "@pytest.mark.forge\ndef test_a(): ...\n\n\nclass TestB:\n    def test_b(self): ...\n", False),
        (HEAD + "pytestmark = pytest.mark.forge\n\n\ndef test_a(): ...\n", True),
        ("class Helper:\n    def test_a(self): ...\n", False),
        ("def helper(): ...\n", False),
        ("def test_a(:\n", False),
    ],
)
def test_only_marked_counts_test_class_methods_and_class_level_marks(source: str, expected: bool) -> None:
    assert only_marked(source, "forge") is expected


def test_unmarked_tests_names_a_method_as_its_class_and_name() -> None:
    source = HEAD + "class TestA:\n    @pytest.mark.forge\n    def test_a(self): ...\n\n    def test_b(self): ...\n"
    assert unmarked_tests(source, "forge") == {"TestA.test_b"}


def test_a_module_pytestmark_list_marks_every_test() -> None:
    source = HEAD + "pytestmark = [pytest.mark.forge]\n\n\ndef test_a(): ...\n\n\ndef test_b(): ...\n"
    assert unmarked_tests(source, "forge") == frozenset()


def test_a_different_mark_name_leaves_the_test_unmarked() -> None:
    source = HEAD + "pytestmark = pytest.mark.other\n\n\ndef test_a(): ...\n"
    assert unmarked_tests(source, "forge") == {"test_a"}


def test_a_parametrize_decorator_is_not_a_forge_mark() -> None:
    source = HEAD + '@pytest.mark.parametrize("a", [1])\ndef test_a(a): ...\n'
    assert unmarked_tests(source, "forge") == {"test_a"}
