"""2026-12-02: an initiative that conflicts with its parent is sent back to build in an `integrate` phase, and that phase's
builder starts from the conflicted merge, markers and both sides present, so its patch is the resolution.

Real `cox lander adopt --apply` and `cox lander once` against a real clone of a real bare origin and the store.

Breadcrumb: the smoke sandbox runs the local forge, and `forge_local.push` answers "stays local until it merges" without
pushing. So this case reaches the lander through `landing_ops.integrate_base` and the filed task's `extra`, with the
conflicted base read from the lander's own clone. It does not reach the push, or the fetch of a branch only origin holds:
those are covered in `src/tools/tests/test_lander.py` (a bare origin, a rejecting pre-receive hook, a second tick), in
`src/graphs/tests/test_landing_git.py` (`ensure_branch(fetch=True)` in a clone that has never seen the branch) and, for the
hop a different clone's epic run makes onto a stale local `epic/<id>/integrate`, in `src/graphs/tests/test_integrate_fetch.py`.
"""

from __future__ import annotations

from smoke.test_lander_lanes import _git, _in_flight, _profile_with_cartridge, _record, _repository


def test_a_conflict_with_the_parent_leaves_the_integrate_base_with_both_sides_and_its_markers(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, _origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    _in_flight(sandbox, repo, "app", "ship")  # the initiative adds ship.txt
    (repo / "ship.txt").write_text("main wrote this\n", encoding="utf-8")  # main adds the same file with other text
    _git(sandbox, repo, "add", "ship.txt")
    _git(sandbox, repo, "commit", "--quiet", "-m", "main: its own ship.txt")
    _git(sandbox, repo, "push", "--quiet", "origin", "main")

    done = sandbox.cox("lander", "once")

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
    assert _record(sandbox, "ship")["state"] == "conflicted"
    row = sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import store_queue; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        "print(json.dumps(next(r for r in store_queue.read(conn, 'ship') if r['task_id'] == 'integrate-rectify')))")
    assert row["extra"]["conflict_paths"] == ["ship.txt"], row
