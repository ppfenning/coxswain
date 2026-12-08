import json
from pathlib import Path

import pytest

from graphs.delivery.checkpoint import CheckpointSignals, Resume, Revise, checkpoint_decision
from graphs.delivery.lifecycle_checkpoints import CONTINUATIONS_MAX, _CheckpointContext, _resume_build
from runner.protocol import BudgetStop

FRACTIONS = (1.0, 2.0)


def test_files_outside_surfaces_revises_with_the_first_path():
    signals = CheckpointSignals(
        spend_usd=1.0,
        guide_usd=2.0,
        checkpoint_index=0,
        turns=3,
        diff_grew=True,
        checks_pass=True,
        files_outside_surfaces=("harness/cli.py", "harness/cos.py"),
    )
    assert checkpoint_decision(signals, FRACTIONS) == Revise(
        "re-scope: partial work touches harness/cli.py outside the task's surfaces"
    )


def test_diff_did_not_grow_revises_with_re_ground():
    signals = CheckpointSignals(
        spend_usd=1.0,
        guide_usd=2.0,
        checkpoint_index=0,
        turns=3,
        diff_grew=False,
        checks_pass=True,
        files_outside_surfaces=(),
    )
    assert checkpoint_decision(signals, FRACTIONS) == Revise(
        "re-ground: no change since the previous checkpoint"
    )


def test_runaway_checkpoint_with_failing_checks_revises_with_split():
    signals = CheckpointSignals(
        spend_usd=1.9,
        guide_usd=1.0,
        checkpoint_index=1,
        turns=9,
        diff_grew=True,
        checks_pass=False,
        files_outside_surfaces=(),
    )
    assert checkpoint_decision(signals, FRACTIONS) == Revise(
        "split: runaway checkpoint reached with the named checks still failing"
    )


def test_otherwise_resumes():
    signals = CheckpointSignals(
        spend_usd=0.5,
        guide_usd=1.0,
        checkpoint_index=0,
        turns=3,
        diff_grew=True,
        checks_pass=False,
        files_outside_surfaces=(),
    )
    assert checkpoint_decision(signals, FRACTIONS) == Resume()


PATCH = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
BUILD = {"patch": PATCH, "summary": "done", "files_touched": ["x.py"], "commands_run": []}


class _Runner:
    """Hands back one scripted outcome per call and records the calls it was asked for."""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def run(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _runaway_stop(spent_usd: float = 6.2, patch: str = PATCH) -> BudgetStop:
    """What a thread that crossed its runaway ceiling raises: a checkpoint stop, not a refusal."""
    return BudgetStop(
        role="build", thread="T-1", session="s1", spent_usd=spent_usd,
        detail="node 'build' failed in claude: error_runaway_ceiling (runaway ceiling $6.00 reached)",
        partial_patch=patch, checkpoint_index=1, num_turns=9,
    )


def _ctx(runs_dir: Path) -> _CheckpointContext:
    return _CheckpointContext(
        checks=(), repo_dir=None, role_budget_usd={}, tier_budget_usd={}, runs_dir=runs_dir, run_id="run-1", task="T-1",
    )


def _ledger(runs_dir: Path) -> list[dict]:
    return [json.loads(line) for line in (runs_dir / "run-1.checkpoints.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("continuations", [0, CONTINUATIONS_MAX, CONTINUATIONS_MAX + 5])
def test_a_build_past_the_runaway_ceiling_goes_to_the_checkpoint_and_resumes_on_go(tmp_path, continuations) -> None:
    runner = _Runner(BUILD)
    build, count, reason, stop, previous, revise = _resume_build(
        runner, context=[], ticket="T-1", budget_usd=None, surfaces=["x.py"], stop=_runaway_stop(50.0),
        continuations=continuations, checkpoint=_ctx(tmp_path),
    )
    assert build == BUILD
    assert (count, reason, revise, previous) == (continuations + 1, "", None, PATCH)
    assert len(runner.calls) == 1 and runner.calls[0]["thread"] == "T-1", "the same thread is resumed"
    (line,) = _ledger(tmp_path)
    assert (line["checkpoint_index"], line["spend_usd"], line["decision"]) == (1, 50.0, "resume")


def test_a_runaway_checkpoint_with_no_go_keeps_the_partial_patch_and_does_not_raise(tmp_path) -> None:
    runner = _Runner()
    build, count, reason, stop, previous, revise = _resume_build(
        runner, context=[], ticket="T-1", budget_usd=None, surfaces=["x.py"], stop=_runaway_stop(),
        continuations=0, checkpoint=_ctx(tmp_path), previous_checkpoint_patch=PATCH,
    )
    assert build is None and reason == ""
    assert revise == "re-ground: no change since the previous checkpoint"
    assert stop.partial_patch == PATCH, "the caller keeps this as the build"
    assert runner.calls == [], "a no-go starts no further call"
    (line,) = _ledger(tmp_path)
    assert (line["checkpoint_index"], line["decision"]) == (1, "revise")


def test_a_resumed_build_that_crosses_the_ceiling_again_is_judged_again(tmp_path) -> None:
    runner = _Runner(_runaway_stop(12.4, PATCH + "+c\n"), BUILD)
    build, count, *_ = _resume_build(
        runner, context=[], ticket="T-1", budget_usd=None, surfaces=["x.py"], stop=_runaway_stop(),
        continuations=0, checkpoint=_ctx(tmp_path),
    )
    assert build == BUILD and count == 2
    assert [line["decision"] for line in _ledger(tmp_path)] == ["resume", "resume"]
