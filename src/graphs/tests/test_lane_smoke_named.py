"""`named_smoke_checks`: the phase smoke's checks plus one line over the smoke files a goal or review names."""

from __future__ import annotations

from harness.lane_smoke import NAMED_SMOKE_TIMEOUT_S, named_smoke_checks

LEVEL = [{"name": "suite", "cmd": "pytest -q smoke", "timeout": 1800}]
LINE = "python -m pytest smoke/test_host_a.py smoke/test_host_b.py"


def test_texts_naming_no_smoke_file_leave_the_level_checks_as_they_are() -> None:
    assert named_smoke_checks(LEVEL, "measure the vendor join", "") == LEVEL
    assert named_smoke_checks([], "measure the vendor join") == []


def test_files_the_goal_and_a_round_name_become_one_named_check_after_the_level_checks() -> None:
    got = named_smoke_checks(LEVEL, "prove smoke/test_host_a.py", "run smoke/test_host_b.py and smoke/test_host_a.py")
    assert got == [*LEVEL, {"name": "named-smoke", "cmd": LINE, "timeout": NAMED_SMOKE_TIMEOUT_S}]


def test_a_phase_with_no_level_checks_still_gets_the_named_check() -> None:
    got = named_smoke_checks([], "", "run smoke/test_host_a.py")
    assert [c["cmd"] for c in got] == ["python -m pytest smoke/test_host_a.py"]


def test_a_level_check_already_running_that_line_is_not_given_it_twice() -> None:
    level = [{"name": "named", "cmd": "python -m pytest smoke/test_host_a.py"}]
    assert named_smoke_checks(level, "smoke/test_host_a.py") == level
