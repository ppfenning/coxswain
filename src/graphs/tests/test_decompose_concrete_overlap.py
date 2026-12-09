"""Concrete-overlap cross-initiative needs: the pure filter and its wiring, on literal rows."""

from __future__ import annotations

from graphs.delivery.initiative_decompose import _with_concrete_needs
from graphs.delivery.open_initiatives import CROSS_NEED_CAP, added_file_needs, concrete_overlap_needs, cross_need_line

_FILE = "src/pkg/mod.py"


def _t(tid: str, state: str | None, *surfaces: str) -> dict[str, object]:
    row: dict[str, object] = {"id": tid, "phase": "p1", "surfaces": list(surfaces)}
    return row if state is None else {**row, "state": state}


def test_a_ready_task_with_the_same_file_adds_nothing() -> None:
    assert concrete_overlap_needs([_FILE], [_t("o-1", "ready", _FILE)]) == []


def test_todo_blocked_and_quarantined_add_nothing() -> None:
    rows = [_t(f"o-{s}", s, _FILE) for s in ("todo", "blocked", "quarantined")]
    assert concrete_overlap_needs([_FILE], rows) == []


def test_a_record_with_no_state_adds_nothing() -> None:
    assert concrete_overlap_needs([_FILE], [_t("o-1", None, _FILE)]) == []


def test_building_and_approved_tasks_are_both_kept_with_their_file() -> None:
    rows = [_t("o-1", "approved", _FILE), _t("o-2", "in_progress", "docs/x.md", _FILE)]
    assert concrete_overlap_needs(["docs/x.md", _FILE], rows) == [
        {"id": "o-2", "file": "docs/x.md"},
        {"id": "o-1", "file": _FILE},
    ]


def test_five_building_tasks_are_cut_to_the_cap_by_id() -> None:
    rows = [_t(f"o-{n}", "in_progress", _FILE) for n in (5, 3, 1, 4, 2)]
    assert CROSS_NEED_CAP == 3
    assert [n["id"] for n in concrete_overlap_needs([_FILE], rows)] == ["o-1", "o-2", "o-3"]


def test_a_task_without_a_shared_path_is_not_kept() -> None:
    assert concrete_overlap_needs([_FILE], [_t("o-1", "in_progress", "src/pkg/other.py")]) == []


def test_a_new_marker_does_not_hide_the_shared_path() -> None:
    rows = [_t("o-1", "in_progress", f"{_FILE} (new)")]
    assert concrete_overlap_needs([f"{_FILE} (new)"], rows) == [{"id": "o-1", "file": _FILE}]


def test_the_body_line_names_the_task_and_the_file() -> None:
    assert cross_need_line({"id": "o-1", "file": _FILE}) == f"Cross-initiative need: o-1 also changes {_FILE}."


def test_wiring_replaces_a_written_foreign_id_and_leaves_own_needs() -> None:
    rows = [{"id": "other", "tasks": [_t("other-a", "in_progress", _FILE), _t("other-b", "ready", _FILE)]}]
    task = {"id": "mine-b", "body": "Do it.", "needs": ["mine-a", "other-b"], "surfaces": [_FILE]}
    (out,) = _with_concrete_needs([task], rows)
    assert out["needs"] == ["mine-a", "other-a"]
    assert out["body"] == f"Do it.\n\nCross-initiative need: other-a also changes {_FILE}."
    assert task["needs"] == ["mine-a", "other-b"]


def test_a_ready_task_that_adds_the_file_is_an_added_file_need() -> None:
    rows = [_t("o-2", "ready", f"{_FILE} (new)"), _t("o-1", "todo", f"{_FILE} (new)"), _t("o-3", "ready", _FILE)]
    assert added_file_needs([_FILE], rows) == [{"id": "o-1", "file": _FILE}, {"id": "o-2", "file": _FILE}]


def test_wiring_keeps_the_edge_to_a_ready_task_that_adds_the_file() -> None:
    rows = [{"id": "other", "tasks": [_t("other-a", "ready", f"{_FILE} (new)")]}]
    task = {"id": "mine-a", "body": "Do it.", "needs": ["other-a"], "surfaces": [_FILE]}
    (out,) = _with_concrete_needs([task], rows)
    assert out["needs"] == ["other-a"]
    assert out["body"] == f"Do it.\n\nCross-initiative need: other-a also changes {_FILE}."


def test_wiring_fills_the_cap_after_the_added_file_needs() -> None:
    building = [_t(f"o-{n}", "in_progress", _FILE) for n in (1, 2, 3)]
    rows = [{"id": "other", "tasks": [_t("o-0", "ready", f"{_FILE} (new)"), *building]}]
    (out,) = _with_concrete_needs([{"id": "mine-a", "needs": [], "surfaces": [_FILE]}], rows)
    assert out["needs"] == ["o-0", "o-1", "o-2"]


def test_wiring_keeps_three_of_four_tasks_that_add_the_file() -> None:
    rows = [{"id": "other", "tasks": [_t(f"o-{n}", "ready", f"{_FILE} (new)") for n in (4, 2, 1, 3)]}]
    (out,) = _with_concrete_needs([{"id": "mine-a", "needs": [], "surfaces": [_FILE]}], rows)
    assert out["needs"] == ["o-1", "o-2", "o-3"]


def test_wiring_adds_nothing_for_a_queued_overlap() -> None:
    rows = [{"id": "other", "tasks": [_t("other-a", "ready", _FILE)]}]
    task = {"id": "mine-a", "body": "Do it.", "needs": [], "surfaces": [_FILE]}
    (out,) = _with_concrete_needs([task], rows)
    assert (out["needs"], out["body"]) == ([], "Do it.")
