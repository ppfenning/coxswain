from harness.stale_base import (
    WRONG_REPOSITORY_PREFIX,
    failing_check_reason,
    is_patch_empty,
    missing_paths,
    no_verify_reason,
    only_harness_faults,
    settle_verdict,
    settled_reason,
    stale_base_reason,
    ticket_paths,
    wrong_repository,
    wrong_repository_reason,
)


def test_a_plain_surface_is_named():
    assert ticket_paths(["src/a/mod.py"], "") == ("src/a/mod.py",)


def test_a_new_surface_is_not_named():
    assert ticket_paths(["src/a/mod.py", "src/a/fresh.py (new)"], "") == ("src/a/mod.py",)


def test_a_body_path_with_directory_and_extension_is_named():
    body = "Edit `src/b/other.py` and read README, docs/notes.md."
    assert ticket_paths([], body) == ("docs/notes.md", "src/b/other.py")


def test_a_duplicate_across_surface_and_body_is_dropped():
    assert ticket_paths(["src/a/mod.py"], "see src/a/mod.py") == ("src/a/mod.py",)


def test_absolute_paths_and_bare_names_are_dropped():
    body = "run /srv/repo/src/x.py then setup.py, src/noext and https://example.org/a/b.html"
    assert ticket_paths(["/srv/repo/src/y.py"], body) == ()


def test_a_body_path_marked_new_is_not_named():
    assert ticket_paths([], "add src/c/fresh.py (new) beside src/c/old.py") == ("src/c/old.py",)


def test_missing_paths_lists_the_absent_ones_sorted():
    tree = {"src/a/mod.py", "src/b/other.py"}
    assert missing_paths(["src/z.py", "src/a/mod.py", "src/b/gone.py"], tree) == ("src/b/gone.py", "src/z.py")


def test_a_directory_prefix_of_a_tree_path_is_present():
    assert missing_paths(["src/a", "src/q"], {"src/a/mod.py"}) == ("src/q",)


def test_patch_empty_is_true():
    assert is_patch_empty("node 'build' patch_empty: the scratch tree has no changes to show for it") is True
    assert is_patch_empty("patch_empty") is True


def test_patch_outside_scratch_is_false():
    msg = "node 'build' patch_outside_scratch: the reported patch is not in the scratch tree"
    assert is_patch_empty(msg) is False


def test_an_unrelated_failure_is_not_patch_empty():
    assert is_patch_empty("node 'build' failed in claude: error_max_turns") is False


def test_the_reason_names_every_missing_path_sorted():
    assert stale_base_reason("t1", ["src/z.py", "src/a.py"]) == (
        "t1: the build base predates files the ticket needs: src/a.py, src/z.py"
    )


def test_paths_all_in_one_other_repository_name_it():
    assert wrong_repository(("src/ui/regatta.rs", "themes/dark.toml"), "coxswain") == "coxswain-dash"


def test_paths_split_unknown_or_own_name_no_repository():
    assert wrong_repository(("src/ui/regatta.rs", "src/tools/x.py"), "coxswain") is None
    assert wrong_repository(("src/ui/regatta.rs", "notes/plain.txt"), "coxswain") is None
    assert wrong_repository(("src/tools/x.py",), "coxswain") is None
    assert wrong_repository((), "coxswain") is None
    assert wrong_repository(("src/ui/regatta.rs",), None) is None


def test_the_wrong_repository_reason_names_the_paths_and_the_repository():
    reason = wrong_repository_reason("t1", ("src/ui/b.rs", "src/ui/a.rs"), "coxswain-dash")
    assert reason == (
        "wrong repository: t1 names src/ui/a.rs, src/ui/b.rs, which belong to coxswain-dash, not this repository"
    )
    assert reason.startswith(WRONG_REPOSITORY_PREFIX)


_PASS = [{"name": "verify-1", "passed": True}, {"name": "verify-2", "passed": True}]


def test_passing_rows_are_satisfied():
    assert settle_verdict(_PASS) is True


def test_a_failing_row_is_failed():
    rows = [_PASS[0], {"name": "verify-2", "passed": False}, {"name": "verify-3", "passed": False}]
    assert settle_verdict(rows) is False


def test_no_check_rows_is_failed():
    assert settle_verdict([]) is False


_TIMED_OUT = {"name": "verify-2", "passed": False, "outcome": "timed_out"}
_UNRUNNABLE = {"name": "verify-3", "passed": False, "outcome": "unrunnable"}
_EXITED = {"name": "verify-4", "passed": False, "outcome": "failed"}


def test_a_timed_out_or_unrunnable_row_alone_is_a_harness_fault():
    assert only_harness_faults([_PASS[0], _TIMED_OUT]) is True
    assert only_harness_faults([_UNRUNNABLE, _TIMED_OUT]) is True


def test_a_row_that_ran_and_failed_is_not_a_harness_fault():
    assert only_harness_faults([_TIMED_OUT, _EXITED]) is False
    assert only_harness_faults(_PASS) is False
    assert only_harness_faults([]) is False


def test_no_verify_reason_names_the_task_the_missing_verify_and_the_failure():
    reason = no_verify_reason("t1", "node 'build' failed: patch_empty")
    assert reason == (
        "empty build: t1: the build produced no change and the task has no verify command "
        "(node 'build' failed: patch_empty)"
    )


def test_settled_reason_names_the_task_and_the_passing_checks():
    assert settled_reason("t1-probe", _PASS) == (
        "t1-probe: the build produced no change and its checks pass: verify-1, verify-2"
    )


def test_failing_check_reason_carries_the_prefix_the_task_and_the_feedback():
    assert failing_check_reason("t1", "verify-1: pytest -q\nexit 1\n1 failed") == (
        "empty build: t1: the build produced no change and the check fails on the branch as it stands:\n"
        "verify-1: pytest -q\nexit 1\n1 failed"
    )
