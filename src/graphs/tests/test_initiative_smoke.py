from harness import initiative_smoke as s
from harness.initiative_smoke import SmokeRow

A, B, C = "smoke/test_a.py", "smoke/test_b.py", "smoke/test_c.py"


def test_a_failed_check_carries_the_ids_under_its_file_only():
    tail = f"FAILED {A}::test_one - boom\nFAILED {B}::test_two - no\nFAILED {A}::test_one - boom\n"
    got = s.row_from_check(A, {"passed": False, "outcome": "failed", "output_tail": tail}, "lane-run")
    assert got == SmokeRow(A, "failed", (f"{A}::test_one",), "lane-run")


def test_a_pass_is_passed_and_a_run_of_skips_only_is_skipped():
    assert s.row_from_check(A, {"passed": True}, "suite") == SmokeRow(A, "passed", (), "suite")
    skips = {"passed": True, "counts": {"skipped": 3}}
    assert s.row_from_check(A, skips, "lane-run") == SmokeRow(A, "skipped", (), "lane-run")
    assert s.row_from_check(A, {"passed": False, "outcome": "skipped"}, "lane-run").status == "skipped"


def test_a_failed_run_with_skips_and_no_passes_is_failed_with_its_ids_not_skipped():
    result = {"passed": False, "counts": {"failed": 1, "skipped": 2}, "output_tail": f"FAILED {A}::t - x"}
    assert s.row_from_check(A, result, "lane-run") == SmokeRow(A, "failed", (f"{A}::t",), "lane-run")


def test_the_suite_row_at_the_tip_is_the_last_one_and_a_stale_or_malformed_row_gives_nothing():
    checks, cmds = [{"passed": True}], [f"python -m pytest {A}"]
    rows = [{"subject_sha": "old", "result_json": {"checks": [], "cmds": []}},
            {"subject_sha": "tip", "result_json": {"checks": [{"passed": False}], "cmds": ["x"]}},
            {"subject_sha": "tip", "result_json": {"checks": checks, "cmds": cmds}}]
    assert s.suite_at_tip(rows, "tip") == (checks, cmds)
    assert s.suite_at_tip(rows[:1], "tip") == ([], [])
    assert s.suite_at_tip([{"subject_sha": "tip", "result_json": {"checks": checks, "cmds": []}}], "tip") == ([], [])
    assert s.suite_at_tip([{"subject_sha": "tip", "result_json": {"checks": "x", "cmds": cmds}}], "tip") == ([], [])
    assert s.suite_at_tip([{"subject_sha": "tip", "result_json": None}], "tip") == ([], [])


def test_a_check_that_could_not_run_is_failed_without_ids():
    assert s.row_from_check(A, {"passed": False, "outcome": "timed_out"}, "lane-run") == SmokeRow(A, "failed", (), "lane-run")


def test_the_suite_s_checks_give_a_row_for_each_file_their_command_names():
    checks = [{"passed": True}, {"passed": False, "output_tail": f"FAILED {B}::t - x"}]
    cmds = [f"python -m pytest {A}", f"python -m pytest {B} {C}"]
    assert s.suite_smoke_rows(checks, cmds) == [
        SmokeRow(A, "passed", (), "suite"), SmokeRow(B, "failed", (f"{B}::t",), "suite"),
        SmokeRow(C, "failed", (), "suite")]
    assert s.suite_smoke_rows(checks, cmds[:1]) == []


def test_the_files_listed_to_run_are_those_the_suite_has_no_row_for():
    suite = [SmokeRow(A, "passed", (), "suite")]
    assert s.unrun_files([A, B, C], suite) == [B, C]


def test_the_suite_s_row_wins_and_a_file_never_run_says_so_instead_of_claiming_a_lane_run():
    suite = [SmokeRow(A, "passed", (), "suite")]
    lane = [SmokeRow(A, "failed", (f"{A}::t",), "lane-run"), SmokeRow(B, "failed", (f"{B}::t",), "lane-run")]
    assert s.merge_rows([A, B, C], suite, lane) == [
        SmokeRow(A, "passed", (), "suite"), SmokeRow(B, "failed", (f"{B}::t",), "lane-run"),
        SmokeRow(C, "skipped", (), "not-run")]


def test_a_file_the_lane_ran_reaches_the_review_input_with_its_row():
    suite = [SmokeRow(A, "passed", (), "suite")]
    ran = [s.row_from_check(B, {"passed": True}, "lane-run")]
    assert s.as_input(s.merge_rows([A, B, C], suite, ran)) == [
        {"path": A, "status": "passed", "failing_ids": [], "source": "suite"},
        {"path": B, "status": "passed", "failing_ids": [], "source": "lane-run"},
        {"path": C, "status": "skipped", "failing_ids": [], "source": "not-run"}]

