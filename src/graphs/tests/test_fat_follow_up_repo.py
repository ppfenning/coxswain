"""The repository a cap approval's cleanup intake names: the one the initiative recorded, never the lane's clone."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agent_tools.follow_up_intake import follow_up_intake_file
from harness.epic_fat_followup import fat_follow_up, file_phase_fat_follow_up

HOME = "/srv/people/demo"
LANE_CLONE = "/srv/wt/demo-initiative.p1-1/_repo"
FINDINGS = [{"kind": "fat", "charter_principle": "A8", "detail": "the docstring narrates the code", "file": "src/a.py"}]


def test_a_recorded_tilde_repo_is_filed_as_recorded() -> None:
    follow_up = fat_follow_up("p1", "demo-initiative", "~/repos/app", FINDINGS)
    assert follow_up is not None

    intake = follow_up_intake_file(follow_up, after="demo-initiative", date="2026-12-14", home=HOME)

    text = "\n".join(str(value) for value in intake.values())
    assert "repo: ~/repos/app" in text.splitlines()
    assert LANE_CLONE not in text


def test_the_edge_files_the_recorded_repo_when_the_context_is_a_lane_clone() -> None:
    seen: list[dict[str, str]] = []

    def file_it(_runs: Any, _workspace: Any, follow_up: dict[str, str], **_kw: Any) -> str:
        seen.append(follow_up)
        return "intake/cleanup.md"

    ctx = SimpleNamespace(
        shared_runner=None, runner=SimpleNamespace(cwd="/srv/ws/main"), repo=LANE_CLONE, initiative_id="demo-initiative",
        file_follow_up=file_it, runs_dir="/srv/runs", date="2026-12-14",
    )
    assert file_phase_fat_follow_up(ctx, "p1", FINDINGS, "~/repos/app") == "intake/cleanup.md"  # type: ignore[arg-type]
    assert [f["repo"] for f in seen] == ["~/repos/app"]
