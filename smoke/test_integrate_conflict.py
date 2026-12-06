"""2026-12-02: an initiative that conflicts with its parent is sent back to build in an `integrate` phase, and that phase's
builder starts from the conflicted merge, markers and both sides present, so its patch is the resolution.

Real `cox lander adopt --apply` and `cox lander once` against a real clone of a real bare origin and the store.

Breadcrumb: the smoke sandbox runs the local forge, and `forge_local.push` answers "stays local until it merges" without
pushing. The lander therefore publishes the conflicted base with `publish_initiative`, which follows the forge with a plain
git push. This case reads the branch back from origin, and a fresh clone of origin stands in for the builder host.
"""

from __future__ import annotations

from pathlib import Path

from smoke.test_lander_lanes import _git, _in_flight, _profile_with_cartridge, _record, _repository


def _conflicted_by_main(sandbox, tmp_path):
    """An initiative `ship` and main both add ship.txt; `cox lander once` sends it back to build. Returns (clone, origin, sent)."""
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")  # the initiative adds ship.txt
    (repo / "ship.txt").write_text("main wrote this\n", encoding="utf-8")  # main adds the same file with other text
    _git(sandbox, repo, "add", "ship.txt")
    _git(sandbox, repo, "commit", "--quiet", "-m", "main: its own ship.txt")
    _git(sandbox, repo, "push", "--quiet", "origin", "main")
    sent = sandbox.cox("lander", "once")
    assert "integrate task integrate-rectify" in sent.stdout, sent.stdout + sent.stderr
    return repo, origin, sent


def test_a_conflict_with_the_parent_leaves_the_integrate_base_with_both_sides_and_its_markers(sandbox, tmp_path):
    repo, origin, done = _conflicted_by_main(sandbox, tmp_path)

    assert "ship sent back to build: integrate task integrate-rectify" in done.stdout, done.stdout + done.stderr
    text = _git(sandbox, repo, "show", "epic/ship/integrate:ship.txt")
    assert "<<<<<<<" in text and "=======" in text and ">>>>>>>" in text, text
    lines = text.splitlines()
    opening = next(n for n, line in enumerate(lines) if line.startswith("<<<<<<<"))
    middle = next(n for n, line in enumerate(lines) if line.startswith("======="))
    closing = next(n for n, line in enumerate(lines) if line.startswith(">>>>>>>"))
    assert opening < middle < closing, text
    assert lines[opening + 1 : middle] == ["ship"], text  # what the initiative wrote to ship.txt in `_in_flight`
    assert lines[middle + 1 : closing] == ["main wrote this"], text
    on_origin = _git(sandbox, repo, "ls-remote", "origin", "refs/heads/epic/ship/integrate").split()
    assert on_origin and on_origin[0] == _git(sandbox, repo, "rev-parse", "epic/ship/integrate").strip(), on_origin
    builder = tmp_path / "builder-host"  # a host that has never seen the branch: it fetches the conflicted base from origin
    _git(sandbox, tmp_path, "clone", "--quiet", str(origin), str(builder))
    fetched = _git(sandbox, builder, "show", "origin/epic/ship/integrate:ship.txt")
    assert "<<<<<<<" in fetched and ">>>>>>>" in fetched, fetched
    assert _record(sandbox, "ship")["state"] == "conflicted"
    row = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import store_queue; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        "print(json.dumps(next(r for r in store_queue.read(conn, 'ship') if r['task_id'] == 'integrate-rectify')))")
    assert row["extra"]["conflict_paths"] == ["ship.txt"], row


def _built_integrate(sandbox, tmp_path, text: str) -> tuple[Path, str]:
    """The conflict made by `_conflicted_by_main`, then the integrate task built with `text` in ship.txt,
    committed on its phase branch and approved at that commit in the store. (the clone, init/ship's tip before the land)."""
    repo, _, _sent = _conflicted_by_main(sandbox, tmp_path)
    before = _git(sandbox, repo, "rev-parse", "init/ship").strip()
    _git(sandbox, repo, "checkout", "--quiet", "epic/ship/integrate")
    (repo / "ship.txt").write_text(text, encoding="utf-8")
    _git(sandbox, repo, "add", "ship.txt")
    _git(sandbox, repo, "commit", "--quiet", "-m", "ship: the resolution")
    tip = _git(sandbox, repo, "rev-parse", "HEAD").strip()
    _git(sandbox, repo, "checkout", "--quiet", "main")
    sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import store_api; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        f"done = store_api.approve_on(conn, 'ship', 'integrate-rectify', {tip!r}, 'smoke', '2026-12-04T00:00:00Z'); "
        "print(json.dumps({'done': type(done).__name__}))")
    return repo, before


def test_an_integrate_build_that_leaves_the_markers_holds_the_land_and_names_the_hunk(sandbox, tmp_path):
    marked = "<<<<<<< ours\nship\n=======\nmain wrote this\n>>>>>>> main\n"
    repo, before = _built_integrate(sandbox, tmp_path, marked)
    held = sandbox.cox("lander", "once")
    assert "ship.txt lines 1-5" in held.stdout + held.stderr, held.stdout + held.stderr
    assert _git(sandbox, repo, "rev-parse", "init/ship").strip() == before, "the initiative branch did not move"


def test_an_integrate_build_that_lost_its_separator_holds_the_land_and_names_the_hunk(sandbox, tmp_path):
    partial = "<<<<<<< ours\nship\nmain wrote this\n>>>>>>> main\n"  # the `=======` line is gone
    repo, before = _built_integrate(sandbox, tmp_path, partial)
    held = sandbox.cox("lander", "once")
    assert "ship.txt lines 1-4" in held.stdout + held.stderr, held.stdout + held.stderr
    assert _git(sandbox, repo, "rev-parse", "init/ship").strip() == before, "the initiative branch did not move"


def test_an_integrate_build_that_keeps_both_sides_is_merged_into_the_initiative(sandbox, tmp_path):
    repo, before = _built_integrate(sandbox, tmp_path, "ship\nmain wrote this\n")
    sandbox.cox("lander", "once")
    assert _git(sandbox, repo, "rev-parse", "init/ship").strip() != before
    assert _git(sandbox, repo, "show", "init/ship:ship.txt").splitlines() == ["ship", "main wrote this"]
