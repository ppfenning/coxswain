"""The scripted runner's `@prompts` hook records each prompt it is asked, so a smoke case can read what a reviewer saw."""

from __future__ import annotations

import json
from pathlib import Path

from runner import ScriptedRunner
from runner.scripted import PROMPTS


def test_the_scripted_runner_appends_each_prompt_to_the_file_the_answers_name(tmp_path: Path) -> None:
    seen = tmp_path / "prompts.jsonl"
    runner = ScriptedRunner({"review": {"verdict": "approve"}, PROMPTS: str(seen)})
    runner.run(role="review", schema={}, prompt="look at smoke/test_a.py", task="t1")
    runner.run(role="review", schema={}, prompt="again", task="t2")
    assert [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()] == [
        {"role": "review", "task": "t1", "prompt": "look at smoke/test_a.py"},
        {"role": "review", "task": "t2", "prompt": "again"}]
