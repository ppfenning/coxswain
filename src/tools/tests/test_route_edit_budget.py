"""`route edit --budget-usd`: a task ticket's own build budget, kept in its `extra` next to who set it.

The pure checks run on literal inputs. The handler tests run `cox route edit` through the real argument table and
`_route_edit` against the sqlite store double of `board_store`, with the cartridge cap read from a cartridge file in
`tmp_path`; nothing is patched."""

from typing import NamedTuple

import pytest

from agent_tools import route_edit, run_store
from agent_tools.cli import main
from core.workstore import FRESH_AFTER_RUN

CAP = 3.0
TICKET = "---\nstate: todo\ntitle: Old title\nid: t1\nphase: p1\nrepo: r\n---\n\nOld body\n"
KEPT = {"id": "t1", "phase": "p1", "repo": "r", FRESH_AFTER_RUN: {"ship": 3}, route_edit.REBUILT_FROM_KEY: ["ship-2"]}


@pytest.mark.parametrize("text, number", [("2", 2.0), ("0.5", 0.5), ("1e1", 10.0), (" 4 ", 4.0)])
def test_a_positive_number_parses(text, number):
    assert route_edit.parse_budget(text) == number


@pytest.mark.parametrize("text", ["abc", "", "0", "-1", "-0.5", "nan", "inf", "-inf", "1,5"])
def test_anything_else_does_not_parse(text):
    assert route_edit.parse_budget(text) is None


@pytest.mark.parametrize("value, cap", [(None, 3.0), (None, None), ("2", 3.0), ("3", 3.0), ("3", 3), ("1000", None)])
def test_a_budget_within_the_cap_or_with_no_cap_has_no_problem(value, cap):
    assert route_edit.budget_problem(value, cap) is None


def test_a_budget_above_the_cap_names_the_value_and_the_cap():
    assert route_edit.budget_problem("3.5", 3.0) == "--budget-usd 3.5 is above the cartridge cap policy.build_budget_usd_max 3"


@pytest.mark.parametrize("value", ["abc", "0", "-2", "nan"])
def test_a_value_that_is_not_a_positive_number_is_refused_with_or_without_a_cap(value):
    expected = f"--budget-usd must be a positive number, not {value!r}"
    assert route_edit.budget_problem(value, 3.0) == expected
    assert route_edit.budget_problem(value, None) == expected


@pytest.mark.parametrize("cap", ["3", True, [3]])
def test_a_cap_that_is_not_a_number_refuses_and_never_reads_as_no_cap(cap):
    assert "build_budget_usd_max must be a number" in str(route_edit.budget_problem("2", cap))


def test_budget_extra_sets_both_keys_and_keeps_every_other_without_touching_its_argument():
    extra = {"id": "t1", "rebuilt_from": ["ship-2"], "budget_usd": 1.0}
    assert route_edit.budget_extra(extra, 2.5, "cox route edit") == {
        "id": "t1", "rebuilt_from": ["ship-2"], "budget_usd": 2.5, "budget_usd_by": "cox route edit"
    }
    assert extra == {"id": "t1", "rebuilt_from": ["ship-2"], "budget_usd": 1.0}
    assert route_edit.budget_extra(None, 2.0, "x") == {"budget_usd": 2.0, "budget_usd_by": "x"}


def test_no_option_at_all_still_says_what_can_be_given():
    assert "--budget-usd" in str(route_edit.check_options(None, None, None, None))


class Board(NamedTuple):
    runs: object
    ws: object
    profile: object
    cartridge: object
    ticket: object


@pytest.fixture
def board(tmp_path, board_store):
    """A profile whose team cartridge caps a build budget at CAP, a task ticket `t1` of `ship` carrying marks in its
    `extra`, and a queued intake, as files in `tmp_path` and rows in its store."""
    ws = tmp_path / "workspace"
    runs = ws / "runs"
    runs.mkdir(parents=True)
    cartridge = tmp_path / "cartridges" / "acme" / "cartridge.yaml"
    cartridge.parent.mkdir(parents=True)
    cartridge.write_text(f"team: acme\npolicy:\n  build_budget_usd_max: {CAP}\n", encoding="utf-8")
    profile = tmp_path / "profile.yaml"
    profile.write_text(
        f"team: acme\nworkspace_dir: {ws}\nharness_dir: {tmp_path / 'harness'}\n"
        f"cartridges_dir: {tmp_path / 'cartridges'}\nprovider_profile: {tmp_path / 'provider.yaml'}\n",
        encoding="utf-8",
    )
    ticket = ws / "work" / "ship" / "p1" / "t1.md"
    ticket.parent.mkdir(parents=True)
    ticket.write_text(TICKET, encoding="utf-8")
    (ws / "intake").mkdir()
    (ws / "intake" / "fix-it.md").write_text("---\nid: fix-it\ntitle: Old\nrepo: r\n---\n\nBody\n", encoding="utf-8")
    rows = (
        {"kind": "intake", "initiative": "intake", "task_id": "fix-it", "phase": "", "state": "queued", "extra": {}},
        {"kind": "task", "initiative": "ship", "task_id": "t1", "phase": "p1", "state": "todo", "title": "Old title",
         "body": "Old body", "extra": dict(KEPT)},
    )
    for row in rows:
        assert run_store.upsert_row_detail(runs, {"needs": [], "surfaces": [], "title": "", "body": "", **row}) == ""
    return Board(runs, ws, profile, cartridge, ticket)


def _edit(board, target, *options):
    return main(["route", "edit", target, *options, "--profile", str(board.profile)])


def _task_extra(board):
    [row] = [r for r in run_store.read_queue(board.runs, "ship", kind="task") if r["task_id"] == "t1"]
    return row["extra"]


def test_a_budget_under_the_cap_lands_in_extra_with_the_setter_and_the_other_keys_kept(board, capsys):
    assert _edit(board, "t1", "--budget-usd", "2.5") == 0
    assert _task_extra(board) == {**KEPT, "budget_usd": 2.5, "budget_usd_by": route_edit.EDITED_BY}
    assert f"budget_usd set to 2.5 by {route_edit.EDITED_BY}" in capsys.readouterr().out


def test_a_budget_equal_to_the_cap_lands(board):
    assert _edit(board, "t1", "--budget-usd", str(CAP)) == 0
    assert _task_extra(board)["budget_usd"] == CAP


def test_a_second_budget_replaces_the_first(board):
    assert _edit(board, "t1", "--budget-usd", "1") == 0
    assert _edit(board, "t1", "--budget-usd", "2") == 0
    assert _task_extra(board) == {**KEPT, "budget_usd": 2.0, "budget_usd_by": route_edit.EDITED_BY}


def test_a_budget_goes_with_another_edit_of_the_same_ticket(board):
    assert _edit(board, "t1", "--budget-usd", "2", "--title", "New title") == 0
    [row] = [r for r in run_store.read_queue(board.runs, "ship", kind="task") if r["task_id"] == "t1"]
    assert (row["title"], row["extra"]["budget_usd"]) == ("New title", 2.0)


def test_a_budget_above_the_cap_is_refused_naming_both_and_the_row_is_unchanged(board, capsys):
    before, text = run_store.read_queue(board.runs), board.ticket.read_text(encoding="utf-8")
    assert _edit(board, "t1", "--budget-usd", "5") == 2
    assert "edit: refused: --budget-usd 5 is above the cartridge cap policy.build_budget_usd_max 3" in capsys.readouterr().out
    assert run_store.read_queue(board.runs) == before
    assert board.ticket.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("value", ["abc", "0", "-2", "nan", "inf"])
def test_a_value_that_is_not_a_positive_number_is_refused_and_the_row_is_unchanged(board, capsys, value):
    before = run_store.read_queue(board.runs)
    assert _edit(board, "t1", f"--budget-usd={value}") == 2
    assert f"--budget-usd must be a positive number, not {value!r}" in capsys.readouterr().out
    assert run_store.read_queue(board.runs) == before


def test_a_cartridge_that_names_no_cap_checks_none(board):
    board.cartridge.write_text("team: acme\n", encoding="utf-8")
    assert _edit(board, "t1", "--budget-usd", "40") == 0
    assert _task_extra(board)["budget_usd"] == 40.0


def test_a_cartridge_cap_that_is_not_a_number_refuses_the_edit(board, capsys):
    board.cartridge.write_text('team: acme\npolicy:\n  build_budget_usd_max: "3"\n', encoding="utf-8")
    before = run_store.read_queue(board.runs)
    assert _edit(board, "t1", "--budget-usd", "2") == 2
    assert "build_budget_usd_max must be a number" in capsys.readouterr().out
    assert run_store.read_queue(board.runs) == before


def test_a_dry_run_reports_the_change_and_writes_nothing(board, capsys):
    before, text = run_store.read_queue(board.runs), board.ticket.read_text(encoding="utf-8")
    assert _edit(board, "t1", "--budget-usd", "2", "--dry-run") == 0
    assert f"budget_usd set to 2 by {route_edit.EDITED_BY}" in capsys.readouterr().out
    assert run_store.read_queue(board.runs) == before
    assert board.ticket.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("target", ["fix-it", "ship"])
def test_an_intake_and_an_initiative_refuse_it_and_nothing_is_written(board, capsys, target):
    before = run_store.read_queue(board.runs)
    assert _edit(board, target, "--budget-usd", "2") == 2
    assert "--budget-usd applies to a task ticket, not an intake or an initiative" in capsys.readouterr().out
    assert run_store.read_queue(board.runs) == before
