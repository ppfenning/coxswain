"""A passing build that touched no files fails its `build` row with the task's own line (`phase_lane.with_build_error`)."""

from __future__ import annotations

import pytest

from harness.phase_lane import empty_build_failure, with_build_error
from harness.store_dialect import JsonObject
from harness.store_steps import step_row, steps_of_result
from harness.store_types import StepRow

LINE = "t1: patch_empty: the build passed with no files touched"


def _row(kind: str, ok: bool, result: JsonObject) -> StepRow:
    return step_row(run_id="r1", step=f"task/t1/{kind}/0", initiative="i", phase="p1", task_id="t1", kind=kind,
                    round_=0, ok=ok, verdict="passed", result=result, finished_at="")


def test_the_build_row_fails_with_the_line_and_the_other_rows_are_kept() -> None:
    plan = _row("plan", True, {"steps": 1})
    build = _row("build", True, {"files_touched": []})

    plan_out, build_out = with_build_error((plan, build), LINE)

    assert plan_out == plan
    assert (build_out["ok"], build_out["verdict"]) == (0, "failed")
    assert build_out["result_json"] == {"files_touched": [], "error": LINE}
    assert build["result_json"] == {"files_touched": []} and build["ok"] == 1  # the input is not changed


def test_a_passing_build_whose_patch_names_no_file_fails_its_row_with_the_line() -> None:
    headerless = "diff --git a/notes/t1.txt b/notes/t1.txt\n"
    result = {"run_id": "r1", "build": {"patch": headerless, "files_touched": []}}
    (build,) = steps_of_result(result, run_id="r1", initiative="i", phase="p1", task="t1", at="")
    assert (build["kind"], build["ok"]) == ("build", 1)  # the row the store marked ok before the fix

    line = empty_build_failure("t1", {"patch": headerless, "files_touched": []})

    assert line == LINE
    (failed,) = with_build_error((build,), LINE)
    assert (failed["ok"], failed["result_json"]["error"]) == (0, LINE)
    assert empty_build_failure("t1", {"patch": "--- a/a.py\n+++ b/a.py\n", "files_touched": []}) is None


@pytest.mark.parametrize("patch", [
    "diff --git a/old.py b/new.py\nsimilarity index 100%\nrename from old.py\nrename to new.py\n",
    "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n",
    "diff --git a/logo.png b/logo.png\nindex 1..2 100644\nBinary files a/logo.png and b/logo.png differ\n",
])
def test_a_rename_a_mode_change_and_a_binary_diff_are_changes_not_empty_builds(patch: str) -> None:
    assert empty_build_failure("t1", {"patch": patch}) is None
