from __future__ import annotations

import pytest

from graphs.delivery.pytest_marks import only_marked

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
