"""`named_smoke_checks`: the phase smoke's checks plus one line over the named smoke files the tip holds; `gated`: the
level checks alone decide the smoke, a failed named check is only recorded."""

from __future__ import annotations

from harness.lane_smoke import NAMED_CHECK, NAMED_SMOKE_TIMEOUT_S, Smoke, gated, named_failed, named_smoke_checks

LEVEL = [{"name": "suite", "cmd": "pytest -q smoke", "timeout": 1800}]
LINE = "python -m pytest smoke/test_host_a.py smoke/test_host_b.py"
LEVEL_PASS = {"name": "suite", "passed": True, "outcome": "passed", "exit_code": 0, "counts": {"passed": 3}}
LEVEL_FAIL = {"name": "suite", "passed": False, "outcome": "failed", "exit_code": 1}
NAMED_PASS = {"name": NAMED_CHECK, "passed": True, "outcome": "passed", "exit_code": 0, "counts": {"passed": 1}}
NAMED_FAIL = {"name": NAMED_CHECK, "passed": False, "outcome": "failed", "exit_code": 1}


def test_no_kept_file_leaves_the_level_checks_as_they_are() -> None:
    assert named_smoke_checks(LEVEL, []) == LEVEL
    assert named_smoke_checks([], []) == []


def test_a_named_file_missing_at_the_tip_adds_no_check() -> None:
    # A review named smoke/test_gone.py and smoke/test_host_a.py; the tip holds only the second, so the lane keeps it.
    got = named_smoke_checks(LEVEL, ["smoke/test_host_a.py"])
    assert [c["cmd"] for c in got] == ["pytest -q smoke", "python -m pytest smoke/test_host_a.py"]


def test_the_kept_files_become_one_named_check_after_the_level_checks() -> None:
    got = named_smoke_checks(LEVEL, ["smoke/test_host_a.py", "smoke/test_host_b.py"])
    assert got == [*LEVEL, {"name": NAMED_CHECK, "cmd": LINE, "timeout": NAMED_SMOKE_TIMEOUT_S}]


def test_the_two_evidence_files_become_one_check_with_room_over_the_measured_run() -> None:
    got = named_smoke_checks([], ["smoke/test_phase_lane.py", "smoke/test_harness_launch.py"])
    assert [c["cmd"] for c in got] == ["python -m pytest smoke/test_phase_lane.py smoke/test_harness_launch.py"]
    assert got[0]["name"] == NAMED_CHECK
    assert NAMED_SMOKE_TIMEOUT_S >= 3 * 274  # the operator ran both files in 274 s


def test_a_phase_with_no_level_checks_still_gets_the_named_check() -> None:
    got = named_smoke_checks([], ["smoke/test_host_a.py"])
    assert [c["cmd"] for c in got] == ["python -m pytest smoke/test_host_a.py"]


def test_a_level_check_already_running_that_line_is_not_given_it_twice() -> None:
    level = [{"name": "named", "cmd": "python -m pytest smoke/test_host_a.py"}]
    assert named_smoke_checks(level, ["smoke/test_host_a.py"]) == level


def test_a_failed_named_check_passes_the_gate_but_is_never_reused() -> None:
    assert gated([LEVEL_PASS, NAMED_FAIL]) == Smoke(True, "passed", reusable=False)
    assert gated([NAMED_FAIL]) == Smoke(True, "failed", reusable=False)
    assert gated([NAMED_FAIL]).ok  # the verdict word reads failed; only ok gates


def test_a_named_result_with_no_level_check_sets_a_verdict_that_is_not_none() -> None:
    assert gated([NAMED_PASS]) == Smoke(True, "passed")
    assert gated([]) == Smoke(True, "none")


def test_named_failed_reads_only_a_named_smoke_result_that_did_not_pass() -> None:
    assert not named_failed([])
    assert not named_failed([LEVEL_FAIL, NAMED_PASS])
    assert named_failed([LEVEL_PASS, NAMED_FAIL])


def test_the_level_checks_alone_decide_the_gate() -> None:
    assert gated([LEVEL_PASS, NAMED_PASS]) == Smoke(True, "passed", reusable=True)
    failed = gated([LEVEL_FAIL, NAMED_PASS])
    assert not failed.ok and failed.verdict == "failed" and "suite" in failed.reason
