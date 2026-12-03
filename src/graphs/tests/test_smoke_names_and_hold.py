"""The phase smoke names every failing or erroring test, and an approve over a red smoke is held as a revise."""

from __future__ import annotations

from harness import lane_smoke, review_loop


def test_named_test_ids_reads_failed_and_error_lines_in_order_and_unique():
    out = "FAILED a.py::t1 - assert 1\nERROR b.py::t2 - fixture\nFAILED a.py::t1 - again\nERROR c.py - collect\n"
    assert lane_smoke.named_test_ids(out) == ["a.py::t1", "b.py::t2"]
    assert lane_smoke.named_test_ids("ERROR b.py::only - fixture") == ["b.py::only"]


def test_failing_tests_prefers_the_ids_read_from_the_full_log_over_the_truncated_tail():
    ids = [f"t.py::test_{n}" for n in range(30)]
    assert lane_smoke.failing_tests({"passed": False, "failed_ids": ids, "output_tail": "FAILED t.py::test_29"}) == ids
    assert lane_smoke.failing_tests({"passed": False, "output_tail": "FAILED t.py::test_29"}) == ["t.py::test_29"]
    assert lane_smoke.failing_tests({"passed": True, "failed_ids": ids}) == []


def test_an_approve_over_a_failed_smoke_is_held_as_a_revise_naming_the_failing_tests():
    red = {"verdict": "failed", "checks": [{"failed_tests": ["a.py::t1", "b.py::t2"]}]}
    held = review_loop.held_by_smoke({"verdict": "approve", "reason": "fine"}, red)
    assert held["verdict"] == "revise"
    assert "a.py::t1, b.py::t2" in str(held["reason"])


def test_a_passed_smoke_or_another_verdict_is_left_as_it_is():
    approve, revise = {"verdict": "approve"}, {"verdict": "revise", "reason": "x"}
    assert review_loop.held_by_smoke(approve, {"verdict": "passed"}) == approve
    assert review_loop.held_by_smoke(approve, {}) == approve
    assert review_loop.held_by_smoke(revise, {"verdict": "failed"}) == revise
