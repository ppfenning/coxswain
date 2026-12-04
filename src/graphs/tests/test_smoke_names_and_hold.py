"""The phase smoke names every failing or erroring test, and an approve over a red smoke is held as a revise."""

from __future__ import annotations

import subprocess
import sys

from harness import checks, lane_smoke, review_loop

SUITE = (
    "import pytest\n\n\n@pytest.fixture\ndef broken():\n    raise RuntimeError('setup')\n\n\n"
    "def test_fails():\n    assert 1 == 2\n\n\ndef test_errors(broken):\n    pass\n\n\ndef test_passes():\n    pass\n"
)


def _pytest(tmp_path, flags: list[str]) -> str:
    (tmp_path / "test_suite.py").write_text(SUITE, encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", *flags, "-p", "no:cacheprovider", "-m", "not forge",
                           "test_suite.py"], cwd=tmp_path, capture_output=True, text=True, check=False)
    return done.stdout + done.stderr


def test_named_test_ids_reads_failed_and_error_lines_in_order_and_unique():
    out = "FAILED a.py::t1 - assert 1\nERROR b.py::t2 - fixture\nFAILED a.py::t1 - again\nERROR c.py - collect\n"
    assert checks.named_test_ids(out) == ["a.py::t1", "b.py::t2"]
    assert checks.failed_test_ids(out) == []  # an error forbids the rerun by id, but not the naming


def test_the_phase_levels_real_pytest_flags_print_the_ids_both_readers_parse_and_rs_alone_prints_none(tmp_path):
    named = _pytest(tmp_path, ["-rfEs"])
    assert checks.named_test_ids(named) == ["test_suite.py::test_fails", "test_suite.py::test_errors"]
    assert checks.failed_test_ids(named) == []  # the error is in the output
    assert checks.failed_test_ids(_pytest(tmp_path, ["-rfs"])) == ["test_suite.py::test_fails"]
    assert checks.named_test_ids(_pytest(tmp_path, ["-rs"])) == []  # the recorded cause: `-rs` names no failure


def test_failing_tests_reads_failed_ids_of_a_failed_check_only():
    ids = [f"t.py::test_{n}" for n in range(30)]
    assert lane_smoke.failing_tests({"passed": False, "failed_ids": ids, "output_tail": "FAILED t.py::other"}) == ids
    assert lane_smoke.failing_tests({"passed": False, "failed_ids": []}) == []
    assert lane_smoke.failing_tests({"passed": True, "failed_ids": ids}) == []


def test_an_approve_over_a_failed_smoke_is_held_as_a_revise_naming_the_failing_tests():
    red = {"verdict": "failed", "checks": [{"failed_tests": ["a.py::t1", "b.py::t2"]}]}
    held = review_loop.held_by_smoke({"verdict": "approve", "reason": "fine"}, red)
    assert held["verdict"] == "revise"
    assert "a.py::t1, b.py::t2" in str(held["reason"])


def test_a_passed_smoke_or_another_verdict_is_left_as_it_is():
    approve, revise = {"verdict": "approve"}, {"verdict": "revise", "reason": "x"}
    quarantine = {"verdict": "quarantine", "reason": "y"}
    assert review_loop.held_by_smoke(approve, {"verdict": "passed"}) == approve
    assert review_loop.held_by_smoke(approve, {}) == approve
    assert review_loop.held_by_smoke(revise, {"verdict": "passed"}) == revise
    assert review_loop.held_by_smoke(revise, {}) == revise
    assert review_loop.held_by_smoke(quarantine, {"verdict": "failed"}) == quarantine


def test_a_revise_over_a_failed_smoke_keeps_its_reason_and_gains_the_red_tests():
    red = {"verdict": "failed", "checks": [{"failed_tests": ["a.py::t1", "b.py::t2"]}]}
    held = review_loop.held_by_smoke({"verdict": "revise", "reason": "rename it"}, red)
    assert held == {"verdict": "revise", "reason": "rename it", "smoke_failed": ["a.py::t1", "b.py::t2"]}
