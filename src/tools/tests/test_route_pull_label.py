"""`route pull --label NAME` considers only the items carrying NAME, PRs included, and files each issue as a draft."""

import json
import os
import sys

from agent_tools import route
from agent_tools.cli import main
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


# -- the command itself: the real `route pull` over the real github adapter, with `gh` answered from a script on PATH --


def _gh_issue(n: int, *labels: str, milestone: str = "") -> dict:
    raw = {
        "number": n, "title": f"Fix {n}", "body": "b", "url": f"https://github.com/a/b/issues/{n}",
        "labels": [{"name": name} for name in ("intake", *labels)],
    }
    return {**raw, "milestone": {"title": milestone}} if milestone else raw


def _pull_command(tmp_path, monkeypatch, issues):
    """A file-mode profile over repo a/b and a `gh` on PATH that lists `issues` and accepts every mark."""
    listing = tmp_path / "listing.json"
    listing.write_text(json.dumps(issues), encoding="utf-8")
    script = tmp_path / "bin" / "gh"
    script.parent.mkdir()
    script.write_text(
        f"#!{sys.executable}\nimport sys\nargs = sys.argv[1:]\n"
        f"print(open({str(listing)!r}).read() if args[:2] == ['issue', 'list'] and 'intake:taken' not in args else '[]')\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(script.parent), os.environ["PATH"]]))
    ws, widget, cartridges = tmp_path / "workspace", tmp_path / "repos" / "widget", tmp_path / "cartridges"
    ws.mkdir()
    (widget / ".git").mkdir(parents=True)
    (cartridges / "acme").mkdir(parents=True)
    (cartridges / "acme" / "cartridge.yaml").write_text("team: acme\n")
    profile = tmp_path / "profile.yaml"
    profile.write_text(
        "team: acme\n"
        f"workspace_dir: {ws}\n"
        "harness_dir: /opt/coxswain-graphs\n"
        f"cartridges_dir: {cartridges}\n"
        "provider_profile: /opt/providers/acme.yaml\n"
        'sources: {"github": {"repos": ["a/b"]}}\n'
        f'repo_map: {{"a/b": "{widget}"}}\n'
    )
    return profile, ws


def _filed(ws) -> list[tuple[str, str]]:
    fronts = (route.parse_frontmatter(p.read_text(encoding="utf-8"))[0] for p in sorted((ws / "intake").glob("*.md")))
    return [(front["link"], front.get("stage", "")) for front in fronts]


def test_the_label_flag_of_the_command_files_only_the_labelled_issues_as_drafts(tmp_path, monkeypatch, capsys):
    issues = [_gh_issue(1), _gh_issue(2, "cox"), _gh_issue(3, "cox", "intake:ready")]
    profile, ws = _pull_command(tmp_path, monkeypatch, issues)
    assert main(["route", "pull", "--label", "cox", "--profile", str(profile)]) == 0
    assert _filed(ws) == [("https://github.com/a/b/issues/2", "draft"), ("https://github.com/a/b/issues/3", "draft")]
    assert "issues/1" not in capsys.readouterr().out


def test_without_the_label_flag_the_command_files_every_issue_as_before(tmp_path, monkeypatch):
    profile, ws = _pull_command(tmp_path, monkeypatch, [_gh_issue(1), _gh_issue(2, "cox")])
    assert main(["route", "pull", "--profile", str(profile)]) == 0
    assert [link for link, _ in _filed(ws)] == ["https://github.com/a/b/issues/1", "https://github.com/a/b/issues/2"]


def test_the_label_flag_keeps_an_unlabelled_issue_out_of_the_notes_and_the_dry_run(tmp_path, monkeypatch, capsys):
    issues = [_gh_issue(1, milestone="Someday"), _gh_issue(2, "cox", milestone="Soon")]
    profile, ws = _pull_command(tmp_path, monkeypatch, issues)
    assert main(["route", "pull", "--label", "cox", "--dry-run", "--profile", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "milestone 'Soon' is not a version" in out
    assert "milestone 'Someday'" not in out and "issues/1" not in out
    assert not list((ws / "intake").glob("*.md"))
