"""`named_smoke_checks`: the phase smoke's checks plus one line over the named smoke files the tip holds; `gated`: the
level checks alone decide the smoke, a failed named check is only recorded."""

from __future__ import annotations

from harness.lane_smoke import (
    NAMED_CHECK,
    NAMED_SMOKE_TIMEOUT_S,
    Smoke,
    gated,
    named_failed,
    named_smoke_checks,
    result_json,
    reusable,
)
from harness.store_steps import check_tail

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


def test_a_phase_with_no_level_checks_still_gets_the_named_check() -> None:
    got = named_smoke_checks([], ["smoke/test_host_a.py"])
    assert [c["cmd"] for c in got] == ["python -m pytest smoke/test_host_a.py"]


def test_a_level_check_already_running_that_line_is_not_given_it_twice() -> None:
    level = [{"name": "named", "cmd": "python -m pytest smoke/test_host_a.py"}]
    assert named_smoke_checks(level, ["smoke/test_host_a.py"]) == level


def test_a_failed_named_check_passes_the_gate_but_is_never_reused() -> None:
    assert gated([LEVEL_PASS, NAMED_FAIL]) == Smoke(True, "passed", reusable=False)
    assert gated([NAMED_FAIL]) == Smoke(True, "failed", reusable=False)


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


def test_a_failed_checks_tail_and_counts_are_stored_and_a_passed_checks_tail_is_not() -> None:
    failed = {**NAMED_FAIL, "output_tail": "a\nE   assert False\n1 failed"}
    passed = {**NAMED_PASS, "output_tail": "noise", "counts": {"passed": 13}}
    stored = result_json("tip", ["c"], "host-a", gated([failed]), [failed, passed])["checks"]
    assert stored[0]["output_tail"] == "a\nE   assert False\n1 failed"
    assert stored[1]["counts"] == {"passed": 13} and "output_tail" not in stored[1]


def test_check_tail_prefers_the_excerpt_and_keeps_the_last_lines() -> None:
    assert check_tail({"excerpt": "x\ny", "output_tail": "z"}) == "x\ny"
    assert check_tail({"output_tail": "\n".join(str(i) for i in range(30))}).splitlines()[-1] == "29"
    assert check_tail({}) == ""


def test_a_stored_row_of_a_failed_named_check_is_never_reused_though_its_ok_is_true() -> None:
    smoke = gated([NAMED_FAIL])
    row = {"ok": 1, "subject_sha": "tip", "result_json": result_json("tip", ["c"], "host-a", smoke, [NAMED_FAIL])}
    assert smoke.ok and smoke.verdict == "failed"
    assert reusable([row], "tip", ["c"], "host-a") is None
