"""`route pull --label NAME` considers only the items carrying NAME, PRs included, and files each issue as a draft."""

from agent_tools import route
from agent_tools.intake_pull_map import PullMap
from agent_tools.sources import Candidate

REPOS = {"a/b": "tools"}


def _issue(n: int, labels=()) -> Candidate:
    return Candidate(title=f"Fix {chr(96 + n)}", body="b", repo="a/b", link=f"l{n}", labels=frozenset(labels))


def _pr(labels=()) -> Candidate:
    return Candidate(title="Pr", body="b", repo="a/b", link="pr1", kind="pr", labels=frozenset(labels))


def _plan(cands, only_label="", **kwargs):
    """Plan as `_pull_source` does: narrow through `labelled_only` once, then plan the rest."""
    considered = route.labelled_only(cands, only_label)
    return route.pull_plan(considered, frozenset(), REPOS, date="2026-12-07", source="github", only_label=only_label, **kwargs)


def _fronts(files: list[dict]) -> list[dict]:
    return [route.parse_frontmatter(text)[0] for mapping in files for text in mapping.values()]


def test_only_the_labelled_issue_is_filed_and_as_a_draft():
    cands = (_issue(1), _issue(2, {"cox"}), _issue(3))
    files, reviews, refusals = _plan(cands, only_label="cox")
    assert (reviews, refusals) == ([], [])
    assert [(f["link"], f["stage"]) for f in _fronts(files)] == [("l2", "draft")]


def test_without_the_flag_all_three_are_filed_as_before():
    files, _, refusals = _plan((_issue(1), _issue(2, {"cox"}), _issue(3)))
    assert refusals == []
    assert [f["link"] for f in _fronts(files)] == ["l1", "l2", "l3"]
    assert all("stage" not in f for f in _fronts(files))


def test_under_the_flag_an_unlabelled_pull_request_is_not_reviewed_and_a_labelled_one_is():
    assert _plan((_pr(), _issue(1, {"cox"})), only_label="cox")[1] == []
    assert _plan((_pr({"cox"}), _issue(1, {"cox"})), only_label="cox")[1] == ["pr1"]
    assert _plan((_pr(), _issue(1)))[1] == ["pr1"]


def test_an_unlabelled_issue_in_an_unmapped_repo_draws_no_refusal_under_the_flag():
    stray = Candidate(title="Other", body="b", repo="x/y", link="l9")
    assert _plan((stray, _issue(2, {"cox"})), only_label="cox")[2] == []
    assert len(_plan((stray, _issue(2, {"cox"})))[2]) == 1


def test_a_ready_label_on_the_labelled_issue_still_files_a_draft():
    cand = _issue(2, {"cox", "intake:ready"})
    ready, _, _ = _plan((cand,), pull_map=PullMap())
    drafted, _, _ = _plan((cand,), only_label="cox", pull_map=PullMap(), default_stage="ready")
    assert [f["stage"] for f in _fronts(ready)] == ["ready"]
    assert [f["stage"] for f in _fronts(drafted)] == ["draft"]
