"""The bad-repo rule on literal inputs, and the edge that feeds it from queued intake rows."""

from pathlib import Path

from agent_tools.chair_decompose_repo import bad_repo_facts, bad_repo_reason
from agent_tools.chair_facts_derive import decompose_bad_repo_edge

ROOT = "/wt/root"


def test_a_repo_under_the_worktrees_root_is_bad_and_named() -> None:
    reason = bad_repo_reason("/wt/root/p1/tree", ROOT, True)
    assert reason is not None and "/wt/root/p1/tree" in reason


def test_the_worktrees_root_itself_is_bad() -> None:
    assert bad_repo_reason(ROOT, ROOT, True) is not None


def test_a_sibling_sharing_the_roots_prefix_is_not_under_it() -> None:
    assert bad_repo_reason("/wt/root-other/repo", ROOT, True) is None


def test_a_repo_missing_on_the_host_is_bad_and_named() -> None:
    reason = bad_repo_reason("/srv/gone", ROOT, False)
    assert reason is not None and "/srv/gone" in reason


def test_a_good_repo_and_an_empty_repo_are_not_bad() -> None:
    assert bad_repo_reason("/srv/repo", ROOT, True) is None
    assert bad_repo_reason("", ROOT, False) is None


def test_facts_keep_only_the_bad_intakes() -> None:
    repos = {"intake/a.md": "/wt/root/x", "intake/b.md": "/srv/repo", "intake/c.md": "/srv/gone"}
    facts = bad_repo_facts(repos, ROOT, {"intake/c.md": False})
    assert sorted(facts) == ["intake/a.md", "intake/c.md"]


def _row(task_id: str, repo: str) -> dict:
    return {"task_id": task_id, "extra": {"repo": repo}}


def test_the_edge_reads_the_filesystem_and_the_recorded_reported_paths(tmp_path: Path) -> None:
    good, missing, inside = tmp_path / "good", tmp_path / "missing", tmp_path / "worktrees" / "p1"
    good.mkdir()
    inside.mkdir(parents=True)
    rows = [_row("a", str(inside)), _row("b", str(good)), _row("c", str(missing))]
    docs = [{"kind": "needs_chair", "cause": "decompose_bad_repo", "intake": "intake/a.md"}]
    bad, reported = decompose_bad_repo_edge(rows, ["intake/a.md", "intake/b.md", "intake/c.md"], docs, str(tmp_path))  # type: ignore[arg-type]
    assert sorted(bad) == ["intake/a.md", "intake/c.md"]
    assert reported == ["intake/a.md"]
