import subprocess
from pathlib import Path

from harness.epic_triage import absent_commands, tree_command_table
from harness.stale_base import (
    MISSING_TARGET_PREFIX,
    WRONG_REPOSITORY_PREFIX,
    CommandTable,
    TableRow,
    absent_from_table,
    command_in_table,
    command_phrases,
    failing_check_reason,
    is_patch_empty,
    missing_paths,
    missing_target_reason,
    no_verify_reason,
    parse_command_table,
    settle_verdict,
    settled_reason,
    split_by_default,
    stale_base_reason,
    ticket_paths,
    used_commands,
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


def test_missing_paths_split_by_what_the_default_branch_has():
    default_tree = {"src/a/mod.py", "src/b/other.py"}
    assert split_by_default(["src/z.py", "src/b/other.py", "src/a"], default_tree) == (
        ("src/a", "src/b/other.py"),
        ("src/z.py",),
    )


def test_nothing_missing_splits_to_nothing():
    assert split_by_default([], {"src/a/mod.py"}) == ((), ())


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


def test_command_phrases_keeps_backticked_program_phrases_of_two_or_more_lowercase_words():
    body = "Add `cox worker service install` and `cox worker service install`; not `cox`, `Cox a b`, `git a b c`."
    assert command_phrases(body) == ("cox worker service install",)


def test_command_phrases_finds_the_commands_the_evidence_ticket_names():
    body = "Adds `cox worker service` so `cox doctor` can check the units; run `cox runs --json` for detail."
    assert command_phrases(body) == ("cox doctor", "cox worker service")


def test_command_phrases_drops_a_phrase_with_a_flag_or_a_path():
    assert command_phrases("run `cox runs --json now` or `cox a src/b.py`") == ()


def test_missing_target_reason_starts_with_the_prefix_and_lists_files_and_commands():
    reason = missing_target_reason("t1-probe", ["src/b.py", "src/a.py"], ["cox worker service install"])
    assert reason.startswith(MISSING_TARGET_PREFIX)
    assert "t1-probe" in reason
    assert "src/a.py, src/b.py, cox worker service install" in reason


def test_a_command_the_ticket_only_adds_is_not_a_used_command():
    assert used_commands("Add `cox zzqx frobnicate widgets` to the installer.") == ()
    assert used_commands("Introduces `cox a b`. Also `cox c d` (new).") == ()


def test_a_command_the_ticket_relies_on_is_a_used_command():
    assert used_commands("Check the units that `cox zzqx frobnicate widgets` writes.") == ("cox zzqx frobnicate widgets",)


def test_a_command_added_in_one_sentence_and_used_in_the_next_is_used():
    assert used_commands("Add `cox a b`. Then run `cox a b` in the doctor.") == ("cox a b",)


ROUTE_TABLE: CommandTable = (
    ("worker", (TableRow("run", "worker"), TableRow("status", "worker"))),
    ("chair", (TableRow("service", "chair"),)),
    (
        "route",
        (
            TableRow("status", "route"),
            # Nested rows name the root group, `route`, not the row above them, as cli_tables_route.py writes them.
            TableRow("launch", "route", (TableRow("epic", "route"), TableRow("route", "route"))),
        ),
    ),
)


def test_a_group_without_the_word_does_not_hold_it_though_another_group_registers_it():
    assert not command_in_table(ROUTE_TABLE, ["worker", "service"])


def test_a_nested_row_naming_the_root_group_resolves_under_the_row_above_it():
    assert command_in_table(ROUTE_TABLE, ["route", "launch", "epic"])
    assert not command_in_table(ROUTE_TABLE, ["route", "epic"])


def test_a_two_word_and_a_three_word_real_command_are_present():
    assert command_in_table(ROUTE_TABLE, ["worker", "run"])
    assert command_in_table(ROUTE_TABLE, ["route", "launch", "route"])


def test_an_unknown_leaf_or_group_is_absent():
    assert absent_from_table(["cox route launch stop", "cox zzqx run", "cox worker run"], ROUTE_TABLE) == (
        "cox route launch stop",
        "cox zzqx run",
    )


def test_the_json_form_parses_to_the_table_and_another_shape_is_refused():
    raw = [["route", [{"name": "launch", "group": "route", "subcommands": [{"name": "epic", "group": "route"}]}]]]
    assert parse_command_table(raw) == (("route", (TableRow("launch", "route", (TableRow("epic", "route"),)),)),)
    assert parse_command_table([["route", [{"name": 3, "group": "route"}]]]) is None
    assert parse_command_table({"route": []}) is None


def test_this_repo_s_own_table_holds_its_nested_commands():
    table = tree_command_table(str(Path(__file__).resolve().parents[3]))
    assert table is not None
    real = [
        "cox route launch epic",
        "cox route chair take",
        "cox route leader status",
        "cox route chair converse send",
        "cox setup store switch",
        "cox setup token status",
    ]
    assert absent_from_table(real, table) == ()


def test_a_coxswain_tree_whose_table_cannot_load_has_no_absent_commands(tmp_path):
    cli = tmp_path / "src" / "tools" / "agent_tools" / "cli.py"
    cli.parent.mkdir(parents=True)
    cli.write_text("def broken(:\n", encoding="utf-8")
    (tmp_path / "src" / "tools" / "agent_tools" / "__init__.py").write_text("", encoding="utf-8")
    registry = tmp_path / "src" / "tools" / "agent_tools" / "registry.py"
    registry.write_text('sub.add_parser("route")\nsub.add_parser("launch")\n', encoding="utf-8")
    for argv in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(tmp_path), *argv], check=True, capture_output=True)
    body = "Edit the installer that `cox worker service` writes, and run `cox route launch`."
    assert tree_command_table(str(tmp_path)) is None
    assert absent_commands(str(tmp_path), body) == ()


def test_a_tree_without_a_command_table_has_no_absent_commands(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    body = "Run `cox zzqx frobnicate widgets` and check what `cox route launch epic` starts."
    assert tree_command_table(str(tmp_path)) is None
    assert absent_commands(str(tmp_path), body) == ()
_PASS = [{"name": "verify-1", "passed": True}, {"name": "verify-2", "passed": True}]


def test_passing_rows_are_satisfied():
    assert settle_verdict(_PASS) is True


def test_a_failing_row_is_failed():
    rows = [_PASS[0], {"name": "verify-2", "passed": False}, {"name": "verify-3", "passed": False}]
    assert settle_verdict(rows) is False


def test_no_check_rows_is_failed():
    assert settle_verdict([]) is False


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


def test_failing_check_reason_with_no_feedback_still_names_the_empty_result_not_patch_empty():
    reason = failing_check_reason("t1", "")
    assert reason.endswith("the check fails on the branch as it stands:\nno check produced a result")
    assert "patch_empty" not in reason


def test_failing_check_reason_carries_the_prefix_the_task_and_the_feedback():
    assert failing_check_reason("t1", "verify-1: pytest -q\nexit 1\n1 failed") == (
        "empty build: t1: the build produced no change and the check fails on the branch as it stands:\n"
        "verify-1: pytest -q\nexit 1\n1 failed"
    )
