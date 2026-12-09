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


def test_the_review_input_rows_are_plain_objects():
    assert s.as_input([SmokeRow(B, "failed", (f"{B}::t",), "lane-run")]) == [
        {"path": B, "status": "failed", "failing_ids": [f"{B}::t"], "source": "lane-run"}]
