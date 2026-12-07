"""`route pull --label NAME` considers only the issues carrying NAME and files each as a draft."""

from agent_tools import cli, route
from agent_tools.cli_route_sync import _only_labelled
from agent_tools.intake_pull_map import PullMap
from agent_tools.sources import Candidate

REPOS = {"a/b": "tools"}


def _issue(n: int, labels=()) -> Candidate:
    return Candidate(title=f"Fix {chr(96 + n)}", body="b", repo="a/b", link=f"l{n}", labels=frozenset(labels))


def _pr() -> Candidate:
    return Candidate(title="Pr", body="b", repo="a/b", link="pr1", kind="pr")


def _plan(cands, **kwargs):
    return route.pull_plan(cands, frozenset(), REPOS, date="2026-12-07", source="github", **kwargs)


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


def test_a_pull_request_is_reviewed_with_and_without_the_flag():
    assert _plan((_pr(), _issue(1)), only_label="cox")[1] == ["pr1"]
    assert _plan((_pr(), _issue(1)))[1] == ["pr1"]


def test_an_unlabelled_issue_in_an_unmapped_repo_draws_no_refusal_under_the_flag():
    stray = Candidate(title="Other", body="b", repo="x/y", link="l9")
    assert _plan((stray, _issue(2, {"cox"})), only_label="cox")[2] == []
    assert len(_plan((stray, _issue(2, {"cox"})))[2]) == 1


def test_a_ready_label_on_the_labelled_issue_still_files_a_draft():
    cand = _issue(2, {"cox", "intake:ready"})
    ready, _, _ = _plan((cand,), pull_map=PullMap())
    drafted, _, _ = _plan((cand,), pull_map=PullMap(), only_label="cox", default_stage="ready")
    assert [f["stage"] for f in _fronts(ready)] == ["ready"]
    assert [f["stage"] for f in _fronts(drafted)] == ["draft"]


def test_the_considered_candidates_are_all_without_a_label_and_prs_plus_labelled_issues_with_one():
    cands = (_issue(1), _issue(2, {"cox"}), _pr())
    assert _only_labelled(cands, "") == cands
    assert _only_labelled(cands, "cox") == (cands[1], cands[2])


def test_the_pull_command_parses_label_and_defaults_it_to_empty():
    parser = cli.build_parser()
    assert parser.parse_args(["route", "pull", "--label", "cox"]).label == "cox"
    assert parser.parse_args(["route", "pull"]).label == ""
