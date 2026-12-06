"""`smoke_files` and `smoke_command` read literal text and build one pytest line."""

from __future__ import annotations

from harness.smoke_proof import smoke_command, smoke_files


def test_text_naming_no_smoke_file_gives_nothing() -> None:
    assert smoke_files("run the unit tests", "") == []


def test_two_files_in_one_text_come_back_in_order() -> None:
    text = "see smoke/test_host_b.py and then smoke/test_host_a.py."
    assert smoke_files(text) == ["smoke/test_host_b.py", "smoke/test_host_a.py"]


def test_a_repeated_file_across_texts_appears_once() -> None:
    assert smoke_files("smoke/test_host_a.py", "again smoke/test_host_a.py, new smoke/test_host_b.py") == [
        "smoke/test_host_a.py",
        "smoke/test_host_b.py",
    ]


def test_a_path_outside_smoke_is_ignored() -> None:
    assert smoke_files("docs/smoke/test_x.py tests/test_x.py xsmoke/test_x.py smoke/helper.py") == []


def test_an_empty_list_gives_no_command_and_files_give_one_line() -> None:
    assert smoke_command([]) is None
    line = smoke_command(["smoke/test_host_a.py", "smoke/test_host_b.py"])
    assert line == "python -m pytest smoke/test_host_a.py smoke/test_host_b.py"


def test_a_path_in_a_sentence_that_says_not_to_run_it_is_still_named() -> None:
    assert smoke_files("do not run smoke/test_host_a.py") == ["smoke/test_host_a.py"]
