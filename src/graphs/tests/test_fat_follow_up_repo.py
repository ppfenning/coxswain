"""The repository a cap approval's cleanup intake names: the one the initiative recorded, never the lane's clone."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from harness.epic_fat_followup import file_phase_fat_follow_up

LANE_CLONE = "/srv/wt/demo-initiative.p1-1/_repo"
FINDINGS = [{"kind": "fat", "charter_principle": "A8", "detail": "the docstring narrates the code", "file": "src/a.py"}]


def test_the_edge_files_the_recorded_repo_when_the_context_is_a_lane_clone(capsys: Any) -> None:
    seen: list[dict[str, str]] = []

    def file_it(_runs: Any, _workspace: Any, follow_up: dict[str, str], **_kw: Any) -> str:
        seen.append(follow_up)
        return "intake/cleanup.md"

    ctx = SimpleNamespace(
        shared_runner=None,
        runner=SimpleNamespace(cwd="/srv/ws/main"),
        repo=LANE_CLONE,
        initiative_id="demo-initiative",
        file_follow_up=file_it,
        runs_dir="/srv/runs",
        date="2026-12-14",
    )
    assert file_phase_fat_follow_up(ctx, "p1", FINDINGS, "~/repos/app") == "intake/cleanup.md"  # type: ignore[arg-type]
    assert [f["repo"] for f in seen] == ["~/repos/app"]

    assert file_phase_fat_follow_up(ctx, "p1", FINDINGS, "") is None  # type: ignore[arg-type]
    assert len(seen) == 1
    assert "not filed: the initiative recorded no repo" in capsys.readouterr().out
