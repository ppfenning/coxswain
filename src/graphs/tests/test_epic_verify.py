"""A ticket's own `verify:` commands run in the harness and land as evidence rows."""

from __future__ import annotations

from test_epic_driver import TASK_IDS, Runner, cart, drive, initiative, new_file_patch, repo  # noqa: F401

from harness.checks import checks_evidence
from harness.epic_build import review_text_of, verify_of
from harness.smoke_proof import smoke_files


def _rows(result: dict, task: str) -> dict[str, str]:
    draft = next(p for p in result["proposals"] if p["kind"] == "draft_pr_create" and p["target"] == task)
    return {row["check"]: row["output"] for row in draft["evidence"]}


def _work(verify: list[str] | None) -> dict:
    work = initiative(two_phases=False)
    if verify is not None:
        next(i for i in work["items"] if i["id"] == "t1-probe")["verify"] = verify
    return work


def test_verify_commands_become_verify_rows_and_a_failure_is_not_a_quarantine(repo, cart, tmp_path) -> None:  # noqa: F811
    result, _ = drive(repo, cart, tmp_path, work=_work(["echo one", "false"]))
    rows = _rows(result, "t1-probe")
    assert rows["verify:1"].startswith("pass") and "one" in rows["verify:1"]
    assert rows["verify:2"].startswith("FAIL")
    assert not any(q["id"] == "t1-probe" for q in result["quarantined"])


def test_the_harness_hands_each_tasks_verify_list_to_a_runner_that_can_use_it(repo, cart, tmp_path) -> None:  # noqa: F811
    runner = Runner({t: new_file_patch(f"{t}.txt") for t in TASK_IDS})
    runner.verify_by_task = {}
    drive(repo, cart, tmp_path, runner=runner, work=_work(["echo one", "false"]))
    assert runner.verify_by_task["t1-probe"] == ["echo one", "false"]


def test_a_runner_without_the_attribute_is_left_alone(repo, cart, tmp_path) -> None:  # noqa: F811
    _, runner = drive(repo, cart, tmp_path, work=_work(["echo one"]))
    assert not hasattr(runner, "verify_by_task")


def test_a_task_without_verify_has_no_verify_rows(repo, cart, tmp_path) -> None:  # noqa: F811
    result, _ = drive(repo, cart, tmp_path, work=_work(None))
    assert not [name for name in _rows(result, "t1-probe") if name.startswith("verify:")]


def test_checks_evidence_prefix_defaults_to_checks_and_a_tail_is_opt_in() -> None:
    passed = [{"name": "a", "cmd": "echo hi", "passed": True, "exit_code": 0, "output_tail": "hi\n"}]
    assert checks_evidence(passed)[0]["check"] == "checks:a"
    assert "hi" not in checks_evidence(passed)[0]["output"]
    row = checks_evidence(passed, prefix="verify", always_tail=True)[0]
    assert row["check"] == "verify:a" and "cmd: echo hi" in row["output"] and "hi" in row["output"]


SMOKE_LINE = "python -m pytest smoke/test_host_a.py"


def _goal_work(goal: str, verify: list[str] | None = None) -> dict:
    work = _work(verify)
    work["phases"] = [{"id": "p1-foundations", "goal": goal}]
    return work


def test_a_smoke_file_the_goal_names_is_run_and_its_output_is_a_phase_smoke_row(repo, cart, tmp_path) -> None:  # noqa: F811
    runner = Runner({t: new_file_patch(f"{t}.txt") for t in TASK_IDS})
    runner.verify_by_task = {}
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=_goal_work("prove smoke/test_host_a.py passes"))
    assert runner.verify_by_task["t1-probe"][-1] == SMOKE_LINE
    row = _rows(result, "t1-probe")["phase smoke"]
    assert "smoke/test_host_a.py" in row
    assert not any(q["id"] == "t1-probe" for q in result["quarantined"])


def test_a_goal_and_body_naming_no_smoke_file_add_no_line_and_no_row(repo, cart, tmp_path) -> None:  # noqa: F811
    runner = Runner({t: new_file_patch(f"{t}.txt") for t in TASK_IDS})
    runner.verify_by_task = {}
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=_goal_work("measure the vendor join"))
    assert runner.verify_by_task["t1-probe"] == []
    assert "phase smoke" not in _rows(result, "t1-probe")


def test_a_ticket_verify_list_that_already_holds_the_smoke_line_is_not_given_it_twice() -> None:
    by_id = {"t1": {"verify": [SMOKE_LINE], "body": "also smoke/test_host_a.py"}}
    assert verify_of(by_id, "t1", "smoke/test_host_a.py") == [SMOKE_LINE]
    assert verify_of(by_id, "t1") == [SMOKE_LINE]
    assert verify_of({"t1": {"verify": ["echo one"]}}, "t1", "smoke/test_host_a.py") == ["echo one", SMOKE_LINE]


def test_review_text_of_gathers_rationale_findings_and_missing_items() -> None:
    saved = {
        "review": {"rationale": "run smoke/test_host_b.py", "findings": [{"detail": "see smoke/test_host_c.py"}]},
        "handoff": {"missing": ["smoke/test_host_d.py"]},
    }
    text = review_text_of(saved)
    assert smoke_files(text) == ["smoke/test_host_b.py", "smoke/test_host_c.py", "smoke/test_host_d.py"]
    assert review_text_of({}) == ""
    by_id = {"t1": {"body": "no files here"}}
    assert verify_of(by_id, "t1", "", text)[-1].endswith("smoke/test_host_d.py")
