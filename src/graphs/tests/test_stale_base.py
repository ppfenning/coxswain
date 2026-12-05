from pathlib import Path

from harness.epic_triage import tree_command_table
from harness.stale_base import (
    MISSING_TARGET_PREFIX,
    WRONG_REPOSITORY_PREFIX,
    CommandTable,
    TableRow,
    absent_from_table,
    command_in_table,
    command_phrases,
    grep_lines,
    is_patch_empty,
    missing_commands,
    missing_paths,
    missing_target_reason,
    parse_command_table,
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


def _in(path: str, *texts: str, start: int = 1) -> list[tuple[str, int, str]]:
    return [(path, start + i, t) for i, t in enumerate(texts)]


def test_missing_commands_lists_the_phrases_no_line_holds():
    lines = _in(
        "cli.py",
        'sub.add_parser("worker")',
        'sub.add_parser("service")',
        'sub.add_parser("install")',
        "def other(): pass",
    )
    assert missing_commands(["cox worker service install", "cox chair queue stop"], lines) == ("cox chair queue stop",)


def test_missing_commands_needs_the_words_in_order():
    phrase = "cox worker service install"
    assert missing_commands([phrase], _in("a.py", "service worker install")) == (phrase,)
    assert missing_commands([phrase], _in("a.py", "worker service installer")) == (phrase,)


def test_a_docstring_naming_the_words_is_not_registration():
    lines = _in("store_ddl_0020.py", "`workers` is one row per worker service, written")
    assert missing_commands(["cox worker service"], lines) == ("cox worker service",)


def test_parser_calls_on_separate_lines_are_registration():
    lines = _in("cli.py", "add_parser('worker')", 'add_parser("service")', 'add_parser("install")')
    assert missing_commands(["cox worker service install"], lines) == ()


def _smoke_units_file() -> list[tuple[str, int, str]]:
    """The shape of a smoke test that drives the chair's own `service` command and asserts a worker's argv list."""
    argv = _in(
        "smoke/test_units.py",
        'assert agent["ProgramArguments"][-7:] == ["worker", "--kind", kind, "--label", "chair", "--profile", str(profile)]',
        start=133,
    )
    call = _in(
        "smoke/test_units.py",
        'status = _cox(install, env, home, "chair", "service", "--install", "--queues", "--label", "chair")',
        start=149,
    )
    return [*argv, *call]


def test_quoted_words_in_an_argv_list_and_a_call_are_not_registration():
    assert missing_commands(["cox worker service"], _smoke_units_file()) == ("cox worker service",)


STORE_CLI = _in(
    "store_cli.py",
    'host = commands.add_parser("host", help="upsert or list the hosts table")',
    'upsert_host = host_actions.add_parser("upsert", help="insert a host")',
    'beat = host_actions.add_parser("beat", help="stamp a time")',
    'route = commands.add_parser("route")',
    'launch = route_actions.add_parser("launch")',
    'epic = launch_actions.add_parser("epic")',
)


def test_a_nested_command_registered_on_separate_lines_is_present():
    assert missing_commands(["cox host beat", "cox route launch epic"], STORE_CLI) == ()


def test_a_nested_command_with_an_unregistered_word_is_missing():
    assert missing_commands(["cox host frobnicate", "cox route launch stop"], STORE_CLI) == (
        "cox host frobnicate",
        "cox route launch stop",
    )


def test_nested_command_words_out_of_order_or_across_files_are_missing():
    assert missing_commands(["cox beat host"], STORE_CLI) == ("cox beat host",)
    split = _in("a.py", 'add_parser("host")') + _in("b.py", 'add_parser("beat")')
    assert missing_commands(["cox host beat"], split) == ("cox host beat",)


def _cli_table() -> list[tuple[str, int, str]]:
    """The shape of the real CLI table: a `worker` group, then a `chair` group whose own `service` sits further down."""
    worker = _in("cli.py", 'name="worker", help="the phase worker"', '"run", "worker", "claim phases"', start=1110)
    chair = _in("cli.py", 'name="chair", help="the chair loop"', '"worker", "chair", "run one kind"', start=1149)
    service = _in("cli.py", '"service", "chair", "write the systemd user unit"', start=1226)
    filler = _in("cli.py", *["    pass"] * 1000, start=1300)
    return [*worker, *chair, *service, *filler]


def test_an_absent_command_whose_quoted_words_are_unrelated_registrations_far_apart_is_missing():
    assert missing_commands(["cox worker service"], _cli_table()) == ("cox worker service",)


def test_a_command_registered_beside_its_group_in_the_same_table_is_present():
    landed = [*_cli_table(), *_in("cli.py", '"service", "worker", "install the worker unit"', start=1140)]
    assert missing_commands(["cox worker service", "cox worker run"], landed) == ()


def test_grep_lines_splits_the_path_and_line_number_from_the_text():
    output = "HEAD:src/a.py:3:x = 1\nHEAD:src/b.py:12:y: dict = {}\nHEAD:src/c.py:x:no number\n"
    assert grep_lines(output) == (("src/a.py", 3, "x = 1"), ("src/b.py", 12, "y: dict = {}"))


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


def test_this_repo_s_own_table_holds_its_nested_commands_and_not_worker_service():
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
    assert absent_from_table([*real, "cox worker service"], table) == ("cox worker service",)
