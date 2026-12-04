"""2026-12-02: an initiative that conflicts with its parent is sent back to build in an `integrate` phase, and that phase's
builder starts from the conflicted merge, markers and both sides present, so its patch is the resolution.

Real `cox lander adopt --apply` and `cox lander once` against a real clone of a real bare origin and the store.

Breadcrumb: the smoke sandbox runs the local forge, and `forge_local.push` answers "stays local until it merges" without
pushing. So here the conflicted base is read from the lander's own clone, not from a fresh clone of origin. The push of
`epic/<initiative>/integrate` to a real origin is covered in `src/tools/tests/test_lander.py` (a bare origin, a rejecting
pre-receive hook); no smoke case reaches it until the local forge pushes that branch.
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
