"""The bad-repo rule on literal inputs, and the edge that feeds it from queued intake rows."""

from pathlib import Path

from agent_tools.chair_decompose_repo import bad_repo_reason, worktrees_root_setting
from agent_tools.chair_facts_derive import decompose_bad_repo_edge

ROOT = "/wt/root"


def test_a_repo_under_the_worktrees_root_is_bad_and_named() -> None:
    reason = bad_repo_reason("/wt/root/p1/tree", ROOT)
    assert reason is not None and "/wt/root/p1/tree" in reason


def test_the_root_itself_is_bad() -> None:
    assert bad_repo_reason(ROOT, ROOT) is not None


def test_a_sibling_whose_name_starts_with_the_root_is_not_bad() -> None:
    assert bad_repo_reason("/wt/root-other/repo", ROOT) is None


def test_a_repo_elsewhere_is_not_bad() -> None:
    assert bad_repo_reason("/srv/elsewhere", ROOT) is None


def test_an_empty_repo_is_not_bad() -> None:
    assert bad_repo_reason("", ROOT) is None


def test_the_root_is_the_cartridges_worktree_root_or_the_default() -> None:
    assert worktrees_root_setting({"landing_areas": {"worktree_root": "~/wt"}}) == "~/wt"
    assert worktrees_root_setting({}) == "~/worktrees"


def _row(task_id: str, repo: str) -> dict:
    return {"task_id": task_id, "extra": {"repo": repo}}


def test_the_edge_flags_a_repo_under_the_root_and_reads_the_reported_paths(tmp_path: Path) -> None:
    home = str(tmp_path)
    rows = [_row("a", "~/worktrees/p1/_repo"), _row("b", "~/repos/app"), _row("c", "~/repos/not-here-but-fine")]
    docs = [{"kind": "needs_chair", "cause": "decompose_bad_repo", "intake": "intake/a.md"}]
    bad, reported = decompose_bad_repo_edge(rows, ["intake/a.md", "intake/b.md", "intake/c.md"], docs, home, {})  # type: ignore[arg-type]
    assert list(bad) == ["intake/a.md"]
    assert reported == ["intake/a.md"]
