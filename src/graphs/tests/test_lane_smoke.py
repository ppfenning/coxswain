"""L2: what one run of a phase's level gate means (`lane_smoke`), pure, no mocks."""

from harness import epic_build, lane_smoke

PASS = {"name": "smoke", "cmd": "pytest -q smoke", "passed": True, "outcome": "passed", "exit_code": 0,
        "counts": {"passed": 12, "skipped": 2}}
SKIPPED = {"name": "smoke", "cmd": "pytest -q smoke", "passed": True, "outcome": "passed", "exit_code": 0,
           "counts": {"skipped": 40}}  # a smoke suite on a machine without docker: every test skipped, exit 0
NO_TESTS = {"name": "unit", "cmd": "pytest -q", "passed": True, "outcome": "skipped", "exit_code": 5, "counts": {}}
SCRIPT = {"name": "wired", "cmd": "./wired.sh", "passed": True, "outcome": "passed", "exit_code": 0, "counts": {}}
FAIL = {"name": "wiring", "cmd": "./wired.sh", "passed": False, "outcome": "failed", "exit_code": 1,
        "output_tail": "notes/t3.txt names no wiring\n"}
UNRUNNABLE = {"name": "smoke", "cmd": "nope", "passed": False, "outcome": "unrunnable", "exit_code": None,
              "error": "No such file or directory: 'nope'"}


def test_no_level_checks_is_a_smoke_that_passed_as_none():
    assert lane_smoke.outcome([]) == lane_smoke.Smoke(True, "none")


def test_every_check_passing_is_passed_and_the_first_failure_is_the_reason():
    assert lane_smoke.outcome([PASS, SCRIPT]) == lane_smoke.Smoke(True, "passed", reusable=True)
    failed = lane_smoke.outcome([PASS, FAIL])
    assert (failed.ok, failed.verdict, failed.harness_fault, failed.reusable) == (False, "failed", False, False)
    assert failed.reason.startswith("the phase smoke failed: configured check failed: wiring")
    assert "notes/t3.txt names no wiring" in failed.reason


def test_a_check_that_could_not_run_is_a_harness_fault():
    smoke = lane_smoke.outcome([UNRUNNABLE])
    assert not smoke.ok and smoke.harness_fault
    assert "harness fault: check 'smoke' could not run" in smoke.reason


def test_a_pass_that_only_skipped_passes_but_is_never_evidence_to_reuse():
    assert lane_smoke.skips_only(SKIPPED) and lane_smoke.skips_only(NO_TESTS)
    assert not lane_smoke.skips_only(PASS) and not lane_smoke.skips_only(SCRIPT)
    assert not lane_smoke.skips_only({"counts": {"failed": 1, "skipped": 2}})
    assert lane_smoke.outcome([PASS, SKIPPED]) == lane_smoke.Smoke(True, "passed", reusable=False)
    assert lane_smoke.outcome([NO_TESTS]) == lane_smoke.Smoke(True, "passed", reusable=False)


def test_the_row_result_names_the_tip_the_commands_the_host_and_each_check():
    smoke = lane_smoke.outcome([PASS, FAIL])
    result = lane_smoke.result_json("abc", ["pytest -q smoke", "./wired.sh"], "host-a", smoke, [PASS, FAIL])
    assert result == {
        "tip": "abc", "cmds": ["pytest -q smoke", "./wired.sh"], "host": "host-a", "reason": smoke.reason,
        "harness_fault": False, "network_fault": False, "reusable": False, "reviewable": True, "flakes": [], "failed": [],
        "checks": [{"name": "smoke", "passed": True, "outcome": "passed", "exit_code": 0,
                    "counts": {"passed": 12, "skipped": 2}},
                   {"name": "wiring", "passed": False, "outcome": "failed", "exit_code": 1,
                    "output_tail": "notes/t3.txt names no wiring"}],
    }
    reused = lane_smoke.result_json("abc", [], "host-a", lane_smoke.Smoke(True, "reused"), [], reused_from="ship.p1-1")
    assert reused["reused_from"] == "ship.p1-1" and reused["checks"] == [] and reused["reusable"] is False


def test_a_check_whose_tail_reports_an_outage_is_a_network_fault_smoke_and_is_recorded_so():
    down = {**FAIL, "output_tail": "curl: (6) Could not resolve host: example.test\n"}
    smoke = lane_smoke.outcome([PASS, down])
    assert (smoke.ok, smoke.network_fault) == (False, True)
    assert lane_smoke.result_json("abc", ["./wired.sh"], "host-a", smoke, [down])["network_fault"] is True
    assert lane_smoke.outcome([FAIL]).network_fault is False
    assert lane_smoke.outcome([PASS]).network_fault is False


def _row(run_id: str, ok: int, sha: str, cmds: list[str], reusable: bool = True,
         host: str = "host-a") -> dict[str, object]:
    return {"run_id": run_id, "ok": ok, "subject_sha": sha,
            "result_json": {"tip": sha, "cmds": cmds, "host": host, "reusable": reusable}}


def test_only_a_real_pass_on_the_same_host_at_the_same_tip_with_the_same_commands_is_reused():
    cmds = ["pytest -q smoke"]
    rows = [_row("r1", 0, "abc", cmds), _row("r2", 1, "old", cmds), _row("r3", 1, "abc", ["other"]),
            _row("r4", 1, "abc", cmds, reusable=False), _row("r5", 1, "abc", cmds, host="host-b"),
            _row("r6", 1, "abc", cmds), _row("r7", 1, "abc", cmds)]
    assert lane_smoke.reusable(rows, "abc", cmds, "host-a") == rows[5]  # the first that qualifies
    assert lane_smoke.reusable(rows, "abc", cmds, "host-b") == rows[4]
    # A failure, another tip, other commands, a pass of skips, another host (or a row reused itself): none stands.
    assert lane_smoke.reusable(rows[:5], "abc", cmds, "host-a") is None
    assert lane_smoke.reusable([], "abc", cmds, "host-a") is None
    assert lane_smoke.reusable(rows, "abc", cmds, "") is None  # a lane that names no host reuses nothing
    # A row written before `reusable` or `host` was recorded is not trusted.
    unhosted = {"run_id": "r8", "ok": 1, "subject_sha": "abc", "result_json": {"tip": "abc", "cmds": cmds, "reusable": True}}
    assert lane_smoke.reusable([unhosted], "abc", cmds, "host-a") is None
    assert lane_smoke.reusable([{"run_id": "r9", "ok": 1, "subject_sha": "abc", "result_json": "{}"}], "abc", [], "host-a") is None


def test_a_pass_of_9_with_126_skipped_on_a_host_without_docker_is_never_reused_on_a_host_with_it():
    """The reviewer's case: with docker hidden, the smoke suite passed 9 and skipped 126. It is a real pass, so a
    lane on that host may reuse it, but a lane of the same phase, tip and commands on another host runs the suite."""
    cmds = ['pytest -q -rfEs smoke -m "not forge"']
    hidden = {"name": cmds[0], "cmd": cmds[0], "passed": True, "outcome": "passed", "exit_code": 0,
              "counts": {"passed": 9, "skipped": 126}}
    smoke = lane_smoke.outcome([hidden])
    assert (smoke.ok, smoke.reusable) == (True, True)  # legitimate skips beside real passes keep reuse
    row = {"run_id": "ship.p1-1", "ok": 1, "subject_sha": "abc",
           "result_json": lane_smoke.result_json("abc", cmds, "no-docker", smoke, [hidden])}
    assert lane_smoke.reusable([row], "abc", cmds, "no-docker") == row
    assert lane_smoke.reusable([row], "abc", cmds, "with-docker") is None
    # The skip-only rule still holds on its own host.
    only = {**hidden, "counts": {"skipped": 135}}
    skipped = {"run_id": "ship.p1-2", "ok": 1, "subject_sha": "abc",
               "result_json": lane_smoke.result_json("abc", cmds, "no-docker", lane_smoke.outcome([only]), [only])}
    assert lane_smoke.reusable([skipped], "abc", cmds, "no-docker") is None


FLAKY = {"name": "smoke", "cmd": "pytest -q smoke", "passed": True, "outcome": "passed", "exit_code": 0,
         "flaky": ["smoke/test_a.py::test_x"], "note": "flaky: smoke/test_a.py::test_x passed on serial rerun",
         "failed": [], "output_tail": "1 failed, 3 passed", "log": "checks/p1/_phase/1.log", "counts": {"passed": 3}}
BROKEN = {"name": "unit", "cmd": "pytest -q", "passed": False, "outcome": "failed", "exit_code": 1,
          "failed": ["t/test_b.py::test_y", "t/test_b.py::test_z"], "output_tail": "FAILED t/test_b.py::test_y\n"}


def test_a_flaky_pass_stays_a_pass_and_stays_reusable_and_names_its_flakes():
    smoke = lane_smoke.outcome([FLAKY])
    assert smoke == lane_smoke.Smoke(True, "passed", reusable=True, flaky=("smoke/test_a.py::test_x",))
    assert lane_smoke.outcome([PASS]).flaky == ()


def test_the_row_keeps_a_flaky_checks_evidence_and_lists_every_flake():
    smoke = lane_smoke.outcome([FLAKY])
    result = lane_smoke.result_json("abc", ["pytest -q smoke"], "host-a", smoke, [FLAKY])
    assert result["flakes"] == ["smoke/test_a.py::test_x"] and result["failed"] == []
    assert result["checks"] == [{
        "name": "smoke", "passed": True, "outcome": "passed", "exit_code": 0, "counts": {"passed": 3},
        "flaky": ["smoke/test_a.py::test_x"], "note": "flaky: smoke/test_a.py::test_x passed on serial rerun",
        "log": "checks/p1/_phase/1.log"}]


def test_the_row_lists_every_failed_id_across_checks_with_the_tail_and_log():
    broken = {**BROKEN, "log": "checks/p1/_phase/2.log"}
    smoke = lane_smoke.outcome([FLAKY, broken])
    assert smoke.ok is False and smoke.flaky == ()
    result = lane_smoke.result_json("abc", ["a", "b"], "host-a", smoke, [FLAKY, broken])
    assert result["failed"] == ["t/test_b.py::test_y", "t/test_b.py::test_z"]
    assert result["flakes"] == ["smoke/test_a.py::test_x"]
    assert result["checks"][1] == {
        "name": "unit", "passed": False, "outcome": "failed", "exit_code": 1,
        "failed": ["t/test_b.py::test_y", "t/test_b.py::test_z"], "output_tail": "FAILED t/test_b.py::test_y",
        "log": "checks/p1/_phase/2.log"}


SUMMARY = "FAILED smoke/test_a.py::test_one - assert 1 == 2\nFAILED smoke/test_b.py::test_two\n1 failed, 203 passed in 3.0s\n"
NAMED = {"name": "smoke", "cmd": "pytest -q -rfEs smoke", "passed": False, "outcome": "failed", "exit_code": 1,
         "output_tail": SUMMARY, "failed": ["smoke/test_a.py::test_one", "smoke/test_b.py::test_two"]}


def test_a_real_failure_is_reviewable_and_its_reason_names_every_failing_test():
    smoke = lane_smoke.outcome([NAMED])
    assert (smoke.ok, smoke.reviewable, smoke.harness_fault) == (False, True, False)
    assert "smoke/test_a.py::test_one" in smoke.reason and "smoke/test_b.py::test_two" in smoke.reason
    row = lane_smoke.result_json("abc", ["pytest"], "host-a", smoke, [NAMED])
    assert row["reviewable"] is True and row["failed"] == ["smoke/test_a.py::test_one", "smoke/test_b.py::test_two"]
    assert "1 failed, 203 passed" in row["checks"][0]["output_tail"]


def test_a_harness_fault_is_not_reviewable():
    assert lane_smoke.outcome([UNRUNNABLE]).reviewable is False


def test_a_failure_whose_tail_reports_an_outage_is_not_reviewable():
    down = {**FAIL, "output_tail": "curl: (6) Could not resolve host: example.test\n"}
    smoke = lane_smoke.outcome([down])
    assert (smoke.ok, smoke.network_fault, smoke.reviewable, smoke.harness_fault) == (False, True, False, False)
    assert lane_smoke.outcome([FAIL]).reviewable is True


def _timed(duration, host="host-a", cmds=("pytest -q smoke",), ok=True, **extra):
    return {"ok": ok, "result_json": {"host": host, "cmds": list(cmds), "duration_s": duration, "reusable": True, **extra}}


def test_the_usual_is_the_median_of_earlier_passed_timed_rows_with_these_commands():
    rows = [_timed(200), _timed(240), _timed(1400), _timed(9, ok=False), _timed(9, cmds=("other",)),
            _timed(9, reused_from="run-1"), {"ok": True, "result_json": {"host": "host-a"}}]
    assert lane_smoke.usual_s(rows, ["pytest -q smoke"]) == 240.0


def test_fewer_than_three_timed_rows_is_no_usual():
    rows = [_timed(200), _timed(240)]
    assert lane_smoke.usual_s(rows, ["pytest -q smoke"]) is None
    assert lane_smoke.usual_s([], []) is None


def test_the_usual_time_ignores_passes_that_only_skipped():
    skipped = [_timed(d, reusable=False) for d in (4.0, 5.0, 6.0)]
    real = [_timed(d) for d in (230.0, 240.0, 250.0)]
    assert lane_smoke.usual_s([*skipped, *real], ["pytest -q smoke"]) == 240.0
    assert lane_smoke.usual_s(skipped, ["pytest -q smoke"]) is None


def test_a_run_over_three_times_its_usual_is_slow_and_one_under_is_not():
    assert lane_smoke.timing(1464, 240) == {"duration_s": 1464, "usual_s": 240, "slow": True}
    assert lane_smoke.timing(700, 240)["slow"] is False
    assert lane_smoke.timing(720, 240)["slow"] is False  # exactly three times is not over it
    assert lane_smoke.timing(5000, None) == {"duration_s": 5000, "usual_s": None, "slow": False}


def test_the_result_carries_the_timing_keys_only_when_the_run_was_timed():
    smoke = lane_smoke.Smoke(True, "passed", reusable=True)
    timed = lane_smoke.result_json("t1", ["c"], "host-a", smoke, [PASS], run_timing=lane_smoke.timing(30.5, None))
    assert (timed["duration_s"], timed["usual_s"], timed["slow"]) == (30.5, None, False)
    reused = lane_smoke.result_json("t1", ["c"], "host-a", smoke, [PASS], reused_from="run-1")
    assert not {"duration_s", "usual_s", "slow"} & set(reused)


def test_an_unset_or_empty_scale_is_one_and_a_number_from_one_to_ten_is_itself():
    assert lane_smoke.scale_of(None) == (1.0, "")
    assert lane_smoke.scale_of("") == (1.0, "")
    assert lane_smoke.scale_of("2") == (2.0, "")
    assert lane_smoke.scale_of("2.5") == (2.5, "")
    assert lane_smoke.scale_of("1") == (1.0, "")
    assert lane_smoke.scale_of("10") == (10.0, "")


def test_a_scale_out_of_range_or_not_a_number_is_one_with_a_problem_naming_the_value():
    for raw in ("0.5", "11", "abc", "nan", "inf"):
        factor, problem = lane_smoke.scale_of(raw)
        assert factor == 1.0 and repr(raw) in problem, (raw, problem)


def test_a_scaled_timeout_is_the_checks_own_or_the_default_times_the_factor_rounded_up():
    own = {"name": "smoke", "cmd": "pytest -q smoke", "timeout": 120}
    bare = {"name": "unit", "cmd": "pytest -q"}
    assert lane_smoke.scale_timeouts([own, bare], 3.0) == [{**own, "timeout": 360}, {**bare, "timeout": 1800}]
    assert lane_smoke.scale_timeouts([{**own, "timeout": 7}], 1.5) == [{**own, "timeout": 11}]  # 10.5 rounds up
    assert lane_smoke.scale_timeouts([{**own, "timeout": 600}], 1.1)[0]["timeout"] == 660  # no float noise upward


def test_a_factor_of_one_returns_equal_entries_and_the_argument_is_never_changed():
    own = {"name": "smoke", "cmd": "pytest -q smoke", "timeout": 120}
    bare = {"name": "unit", "cmd": "pytest -q"}
    checks = [own, bare]
    assert lane_smoke.scale_timeouts(checks, 1.0) == [own, bare]
    scaled = lane_smoke.scale_timeouts(checks, 2.0)
    assert scaled is not checks and scaled[0] is not own
    assert checks == [{"name": "smoke", "cmd": "pytest -q smoke", "timeout": 120}, {"name": "unit", "cmd": "pytest -q"}]


def test_the_whole_smoke_command_is_recognised_with_a_marker_and_either_slash():
    assert lane_smoke.runs_whole_smoke('pytest -q -rfEs smoke -m "not forge"')
    assert lane_smoke.runs_whole_smoke('pytest -q -m "not forge" smoke/')
    assert lane_smoke.runs_whole_smoke("./bin/pytest -q -rs smoke")


def test_the_whole_smoke_command_is_recognised_behind_python_dash_m_or_uv_run():
    assert lane_smoke.runs_whole_smoke("python -m pytest -q smoke")
    assert lane_smoke.runs_whole_smoke('python3 -m pytest -q -rs smoke -m "not forge"')
    assert lane_smoke.runs_whole_smoke("python3.12 -m pytest -q smoke/")
    assert lane_smoke.runs_whole_smoke("uv run pytest -q smoke")
    assert lane_smoke.runs_whole_smoke("uv run --frozen pytest -q smoke")
    assert not lane_smoke.runs_whole_smoke("uv run --frozen pytest -q smoke/test_x.py")
    assert not lane_smoke.runs_whole_smoke("python -m pytest -q smoke/test_x.py")
    assert not lane_smoke.runs_whole_smoke("python -m pytest -q src/graphs")
    assert not lane_smoke.runs_whole_smoke("python -m pip install smoke")
    assert not lane_smoke.runs_whole_smoke("uv run ruff check smoke")


def test_the_whole_smoke_command_is_not_recognised_for_a_file_a_node_or_another_directory():
    assert not lane_smoke.runs_whole_smoke("pytest -q smoke/test_x.py")
    assert not lane_smoke.runs_whole_smoke("pytest -q smoke/test_x.py::test_a")
    assert not lane_smoke.runs_whole_smoke("pytest -q smoke smoke/test_x.py")
    assert not lane_smoke.runs_whole_smoke("pytest -q src/graphs")
    assert not lane_smoke.runs_whole_smoke("pytest -q -m smoke")  # `smoke` is a marker here, not the directory
    assert not lane_smoke.runs_whole_smoke("cd src/graphs && pytest -q smoke")


def test_a_whole_smoke_task_check_takes_the_phase_smokes_timeout_unless_its_own_is_larger():
    level = [{"name": "smoke", "cmd": 'pytest -q -rfEs smoke -m "not forge"', "timeout": 2400}]
    bare = {"name": "smoke", "cmd": "pytest -q -rs smoke"}
    small = {"name": "smoke90", "cmd": "pytest -q smoke", "timeout": 90}
    large = {"name": "smoke5000", "cmd": "pytest -q smoke", "timeout": 5000}
    narrowed = {"name": "one", "cmd": "pytest -q smoke/test_x.py"}
    unit = {"name": "unit", "cmd": "cd src/graphs && pytest -q"}
    assert lane_smoke.with_suite_timeout([bare, small, large, narrowed, unit], level) == [
        {**bare, "timeout": 2400}, {**small, "timeout": 2400}, large, narrowed, unit]


def test_with_no_whole_smoke_level_check_the_task_checks_are_unchanged():
    bare = {"name": "smoke", "cmd": "pytest -q -rs smoke"}
    other = [{"name": "unit", "cmd": "pytest -q", "timeout": 2400}, {"name": "one", "cmd": "pytest smoke/test_x.py"}]
    assert lane_smoke.with_suite_timeout([bare], []) == [bare]
    assert lane_smoke.with_suite_timeout([bare], other) == [bare]
    assert lane_smoke.with_suite_timeout([bare], [{"name": "smoke", "cmd": "pytest smoke"}]) == [bare]  # no mark: 600


def test_a_grant_names_the_check_and_the_seconds_it_got_after_the_factor():
    bare = {"name": "smoke", "cmd": "pytest -q smoke"}
    large = {"name": "big", "cmd": "pytest -q smoke", "timeout": 5000}
    level = [{"name": "smoke", "cmd": "pytest -q smoke", "timeout": 2400}]
    granted = lane_smoke.with_suite_timeout([bare, large], level)
    assert lane_smoke.suite_timeout_grants([bare, large], granted, lane_smoke.scale_timeouts(granted, 1.0)) == [
        ("smoke", 2400)]
    assert lane_smoke.suite_timeout_grants([bare, large], granted, lane_smoke.scale_timeouts(granted, 3.0)) == [
        ("smoke", 7200)]


def test_a_factor_other_than_one_or_a_problem_earns_one_timeouts_row_and_a_plain_factor_none():
    assert epic_build.timeout_scale_rows(1.0, "") == []
    assert epic_build.timeout_scale_rows(3.0, "") == [
        {"check": "checks:timeouts", "output": "the task checks' timeouts are scaled by 3"}
    ]
    (row,) = epic_build.timeout_scale_rows(1.0, "COX_SMOKE_TIMEOUT_SCALE='x' is not a number")
    assert row["check"] == "checks:timeouts" and "scaled by 1: COX_SMOKE_TIMEOUT_SCALE='x'" in str(row["output"])


def test_a_check_given_the_smoke_suites_timeout_is_named_in_the_timeouts_row_with_its_seconds():
    assert epic_build.timeout_scale_rows(1.0, "", [("smoke", 2400)]) == [
        {"check": "checks:timeouts", "output": "check 'smoke' took the smoke suite's timeout and got 2400 seconds"}]
    (row,) = epic_build.timeout_scale_rows(3.0, "", [("smoke", 7200)])
    assert row["output"] == ("the task checks' timeouts are scaled by 3; "
                             "check 'smoke' took the smoke suite's timeout and got 7200 seconds")
