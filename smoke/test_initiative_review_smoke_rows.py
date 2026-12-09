"""The initiative review's reviewer is shown the smoke row the lane ran for a smoke file the initiative adds.

The initiative `ship` adds `smoke/test_note.py`, which the suite (`suite.sh`) does not select. The lane runs it at the
tip, and the prompt the stand-in reviewer receives names the file with a passed row. The stand-in is the scripted
runner, told through its `@prompts` answer to record each prompt it was asked.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from smoke import plan
from smoke.test_initiative_review import (
    APPROVE,
    _build,
    _claim_once,
    _machine,
    _phases_built_and_merged,
    _plan_answers,
    _queued_review,
)

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def review_machine(launchable, repo) -> Iterator[tuple]:
    for sandbox, name, env in _machine(launchable, repo.path):
        yield sandbox, name, env, launchable, repo.path


def test_the_initiative_review_prompt_names_the_added_smoke_file_with_its_passed_row(review_machine):
    sandbox, name, env, launchable, clone = review_machine
    note = "smoke/test_note.py"
    seen = launchable.answers.with_name("prompts.jsonl")
    added = plan.new_file_patch("notes/a.txt", "a") + plan.new_file_patch(note, "def test_note(): pass")
    launchable.scripted({**_plan_answers(p1_review_1=APPROVE, p2_review_1=APPROVE, initiative_review_1=APPROVE),
                         "build@a": {**_build("a", "notes/a.txt"), "patch": added, "files_touched": ["notes/a.txt", note]},
                         "@prompts": str(seen)})
    _phases_built_and_merged(sandbox, env, name, clone)
    _queued_review(sandbox)
    _claim_once(sandbox, env, name)

    calls = [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()]
    (prompt,) = [c["prompt"] for c in calls if c["role"] == "review_phase" and c["task"] == "initiative-review-1"]
    assert f"- {note}: passed (lane-run)" in prompt, prompt
    assert "These smoke rows were run by the lane at the tip under review." in prompt, prompt
    assert "Changed smoke files with no row" not in prompt, prompt
