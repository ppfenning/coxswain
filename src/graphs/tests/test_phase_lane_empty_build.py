"""A passing build that touched no files fails its `build` row with the task's own line (`phase_lane.with_build_error`)."""

from __future__ import annotations

from harness.epic_batch import empty_build_failure
from harness.phase_lane import with_build_error
from harness.store_steps import step_row

LINE = "t1: patch_empty: the build passed with no files touched"


def _row(kind: str, ok: bool, result: dict) -> dict:
    return dict(step_row(run_id="r1", step=f"task/t1/{kind}/0", initiative="i", phase="p1", task_id="t1", kind=kind,
                         round_=0, ok=ok, verdict="passed", result=result, finished_at=""))


def test_the_build_row_fails_with_the_line_and_the_other_rows_are_kept() -> None:
    plan = _row("plan", True, {"steps": 1})
    build = _row("build", True, {"files_touched": []})

    plan_out, build_out = with_build_error((plan, build), LINE)  # type: ignore[arg-type]

    assert plan_out == plan
    assert (build_out["ok"], build_out["verdict"]) == (0, "failed")
    assert build_out["result_json"] == {"files_touched": [], "error": LINE}
    assert build["result_json"] == {"files_touched": []} and build["ok"] == 1  # the input is not changed


def test_the_line_for_a_build_with_no_files_is_the_one_the_row_carries() -> None:
    assert empty_build_failure("t1", {"patch": "", "files_touched": []}) == LINE
    assert empty_build_failure("t1", {"patch": "diff", "files_touched": ["a.py"]}) is None
