"""The initiative review's ticket names the smoke files the lane holds a row for, and the changed ones it holds none for.

Literal inputs to the pure ticket builders in `graphs.delivery.phase_review`; nothing is patched.
"""

from __future__ import annotations

import json
from pathlib import Path

from graphs.delivery import phase_review
from runner import ScriptedRunner
from runner.scripted import PROMPTS

ROWS = [{"path": "smoke/test_a.py", "status": "passed", "failing_ids": [], "source": "lane-run"},
        {"path": "smoke/test_b.py", "status": "failed", "failing_ids": ["smoke/test_b.py::test_one"], "source": "suite"}]
PATCH = "".join(f"diff --git a/{name} b/{name}\nnew file mode 100644\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1 @@\n+x\n"
                for name in ("smoke/test_a.py", "smoke/test_b.py", "smoke/test_new.py", "smoke/conftest.py", "lib/test_c.py"))
BASE = {"initiative": "ship", "round": 1, "goal": "Ship it.", "scope": "initiative", "patch": PATCH}


def test_changed_smoke_files_are_the_test_files_directly_under_smoke() -> None:
    assert phase_review._changed_smoke_files(PATCH) == ["smoke/test_a.py", "smoke/test_b.py", "smoke/test_new.py"]
    assert phase_review._changed_smoke_files("") == []


def test_every_row_file_and_status_is_in_the_ticket_with_who_ran_it() -> None:
    ticket = phase_review._ticket({**BASE, "smoke_rows": ROWS})
    assert "- smoke/test_a.py: passed (lane-run)" in ticket
    assert "- smoke/test_b.py: failed (suite), failing: smoke/test_b.py::test_one" in ticket
    assert "These smoke rows were run by the lane at the tip under review." in ticket


def test_a_file_with_a_lane_row_is_evidence_and_asking_for_its_row_is_a_harness_fault() -> None:
    ticket = phase_review._ticket({**BASE, "smoke_rows": ROWS})
    assert "A file with a lane row at this tip is evidence for the H10 second question" in ticket
    assert "Asking for a row the lane already produced is a harness fault, not a revision reason." in ticket


def test_a_changed_smoke_file_with_no_row_is_listed_under_its_own_heading() -> None:
    ticket = phase_review._ticket({**BASE, "smoke_rows": ROWS})
    assert "Changed smoke files with no row at this tip:\n- smoke/test_new.py" in ticket
    heading = ticket.split("Changed smoke files with no row at this tip:")[1].split("\n\n")[0]
    assert "smoke/test_a.py" not in heading and "smoke/conftest.py" not in heading


def test_no_heading_when_every_changed_file_has_a_row() -> None:
    rows = [*ROWS, {"path": "smoke/test_new.py", "status": "passed", "failing_ids": [], "source": "lane-run"}]
    assert "Changed smoke files with no row" not in phase_review._ticket({**BASE, "smoke_rows": rows})


def test_without_rows_the_ticket_is_what_it_was() -> None:
    expected = "\n".join(["Initiative ship as a whole, review round 1.",
                          "THE INITIATIVE'S GOAL, which is what you are judging against:\nShip it.",
                          phase_review.INITIATIVE_QUESTIONS])
    assert phase_review._ticket(BASE) == expected
    assert phase_review._ticket({**BASE, "smoke_rows": []}) == expected
    assert phase_review._lane_rows_notes([], ["smoke/test_new.py"]) == []


def test_a_phase_ticket_ignores_smoke_rows() -> None:
    phase = {"phase": "p1", "initiative": "ship", "round": 1, "goal": "Ship it.", "patch": PATCH}
    assert phase_review._ticket({**phase, "smoke_rows": ROWS}) == phase_review._ticket(phase)


def test_the_scripted_runner_appends_each_prompt_to_the_file_the_answers_name(tmp_path: Path) -> None:
    seen = tmp_path / "prompts.jsonl"
    runner = ScriptedRunner({"review": {"verdict": "approve"}, PROMPTS: str(seen)})
    runner.run(role="review", schema={}, prompt="look at smoke/test_a.py", task="t1")
    runner.run(role="review", schema={}, prompt="again", task="t2")
    assert [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()] == [
        {"role": "review", "task": "t1", "prompt": "look at smoke/test_a.py"},
        {"role": "review", "task": "t2", "prompt": "again"}]
