"""The epic phase files the fat a cap round approved over as one follow-up intake that waits on the initiative."""

# ruff: noqa: F811 -- the imported fixtures are the test arguments of the same names

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from test_epic_driver import SPECS, Runner, cart, drive, initiative, new_file_patch, repo  # noqa: F401 -- fixtures

from agent_tools.follow_up_intake import file_follow_up
from graphs._spec import GraphSpec
from graphs.delivery import lifecycle_propose
from harness.epic_fat_followup import fat_follow_up, fat_follow_up_of

FINDINGS = [
    {"kind": "fat", "charter_principle": "A8", "detail": "the docstring narrates the code", "file": "src/a.py"},
    {"kind": "style", "claim": "name shadows a builtin", "detail": "rename `id`", "file": ""},
]


def test_a_deferred_list_gives_a_follow_up_naming_the_task_and_each_finding() -> None:
    got = fat_follow_up("t1-probe", "schema probe", "demo-initiative", "~/repos/demo", FINDINGS)

    assert got is not None
    assert set(got) == {"title", "repo", "lint", "body"}
    assert "t1-probe" in got["title"] and "cleanup" in got["title"].lower()
    assert got["repo"] == "~/repos/demo"
    assert "\n" not in got["lint"] and got["lint"].endswith(".")
    assert "approved at the round cap on these findings alone" in got["body"]
    assert "- fat in src/a.py: A8: the docstring narrates the code" in got["body"]
    assert "- style: name shadows a builtin: rename `id`" in got["body"]


@pytest.mark.parametrize("deferred", [[], None, "fat", [None, 3]], ids=["empty", "none", "text", "not-findings"])
def test_an_empty_or_absent_list_gives_no_follow_up(deferred: object) -> None:
    assert fat_follow_up("t1-probe", "schema probe", "demo-initiative", "~/repos/demo", deferred) is None


def test_the_follow_up_of_a_result_reads_the_fix_loop_and_the_task_item() -> None:
    item = {"id": "t1-probe", "title": "schema probe", "repo": "~/repos/demo"}
    result = {"ticket": "t1-probe", "fix_loop": {"deferred_fat": FINDINGS}}

    got = fat_follow_up_of(result, item, "demo-initiative")

    assert got is not None and got["repo"] == "~/repos/demo" and "schema probe" in got["title"]
    assert fat_follow_up_of({"fix_loop": {"attempts": 1}}, item, "demo-initiative") is None
    assert fat_follow_up_of({}, item, "demo-initiative") is None


def _specs(shape: Callable[[dict], dict]) -> dict[str, GraphSpec]:
    """The driver's specs with the lifecycle's real result reshaped by `shape`, as a cap round would leave it."""

    def run(args, runner, *rest, **kwargs):
        return shape(lifecycle_propose.run(args, runner, *rest, **kwargs))

    return {**SPECS, "lifecycle": GraphSpec(name="lifecycle", graph_name="lifecycle-propose", run=run)}


def _deferred(result: dict) -> dict:
    return {**result, "fix_loop": {**result["fix_loop"], "deferred_fat": FINDINGS}}


def _plain(result: dict) -> dict:
    return result


def _exhausted_on_correctness(result: dict) -> dict:
    """No draft proposal, the loop stopped at its attempts, and a correctness finding stands."""
    review = {"verdict": "revise", "findings": [{"kind": "correctness", "detail": "drops a row", "file": "a.py"}]}
    return {
        **result,
        "proposals": [],
        "review": review,
        "fix_loop": {**result["fix_loop"], "stopped": "attempts_exhausted", "attempts": 2},
    }


def _run(repo, cart, tmp_path, monkeypatch, shape, *, filer=file_follow_up):
    """One epic run of one task in one phase; the workspace is a folder of `tmp_path` and the process's cwd."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    work = initiative(two_phases=False)
    work["items"] = [{**work["items"][0], "repo": "~/repos/demo"}]
    result, _ = drive(
        repo, cart, tmp_path, runner=Runner({"t1-probe": new_file_patch("t1-probe.txt")}), work=work,
        specs=_specs(shape), file_follow_up=filer,
    )
    return result, sorted(workspace.rglob("*.md"))


def test_an_approved_task_with_deferred_fat_writes_one_intake_waiting_on_the_initiative(
    repo, cart, tmp_path, monkeypatch
) -> None:
    result, filed = _run(repo, cart, tmp_path, monkeypatch, _deferred)

    assert result["quarantined"] == []
    assert [path.relative_to(tmp_path / "workspace").as_posix() for path in filed] == [
        "intake/2026-09-01-cleanup-after-t1-probe-schema-probe.md"
    ]
    text = filed[0].read_text(encoding="utf-8")
    assert "after: [demo-initiative]" in text
    assert "repo: ~/repos/demo" in text
    assert "the docstring narrates the code" in text
    task = next(t for t in result["tasks"] if t["id"] == "t1-probe")
    assert {"check": "fat follow-up", "output": "intake/2026-09-01-cleanup-after-t1-probe-schema-probe.md"} in task[
        "evidence"
    ]


def test_an_approved_task_with_no_deferred_fat_files_nothing(repo, cart, tmp_path, monkeypatch) -> None:
    result, filed = _run(repo, cart, tmp_path, monkeypatch, _plain)

    assert result["quarantined"] == []
    assert filed == []
    task = next(t for t in result["tasks"] if t["id"] == "t1-probe")
    assert all(row["check"] != "fat follow-up" for row in task["evidence"])


def test_a_filing_that_returns_none_prints_one_line_and_leaves_the_task_approved(
    repo, cart, tmp_path, monkeypatch, capsys
) -> None:
    def refuse(runs_dir: Path, workspace: Path, follow_up, *, after: str, date: str, home: str) -> None:
        return None

    result, filed = _run(repo, cart, tmp_path, monkeypatch, _deferred, filer=refuse)

    assert result["quarantined"] == []
    assert filed == []
    assert capsys.readouterr().out.count("fat follow-up: 'Cleanup after t1-probe: schema probe' was not filed") == 1


def test_a_task_stopped_at_attempts_exhausted_on_a_correctness_finding_is_still_refused(
    repo, cart, tmp_path, monkeypatch
) -> None:
    result, filed = _run(repo, cart, tmp_path, monkeypatch, _exhausted_on_correctness)

    assert [(q["id"], q["kind"]) for q in result["quarantined"]] == [("t1-probe", "refused")]
    assert filed == []
