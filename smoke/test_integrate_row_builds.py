"""A conflicted initiative's `integrate` row is claimed by the real worker and builds its integrate task, instead of
finishing failed with `routing: <initiative> has no phase integrate` (exit 2), a phase no decomposed ticket names.

The machine is `test_phase_lane.py`'s (`lane_machine`): the chair's tick has queued the initiative's phase row. `main`
and `init/ship` then each add `clash.txt` with other text, so merging main into the initiative conflicts, and the
lander's own send-back (`_send_back_initiative`, through the ports `cox lander once` builds) files the integrate task
with its `file_rectify` and moves the landing record to `conflicted`. The lander publishes the conflicted merge on the
integrate branch, markers and both sides present, so the task's scripted build is the resolution: it rewrites
`clash.txt` to keep both sides, as a rectify build that leaves the markers is refused. The next chair tick queues the
integrate row and `cox worker once` claims it. The build must land as a commit on the integrate branch, on origin, and
the row must finish.
"""

from __future__ import annotations

import difflib

from smoke import test_phase_lane as lanes
from smoke.test_lander_lanes import _record
from smoke.test_phase_lane import INIT, INITIATIVE, Worker, _answers, _owner

lane_machine = lanes.lane_machine  # the machine this test requests, as a fixture of this module too

LEASE_S = 48  # `--lease-s`: harness.phase_pick.MIN_LEASE_S
INTEGRATE = "integrate"
INTEGRATE_BRANCH = f"epic/{INITIATIVE}/{INTEGRATE}"
NO_PHASE = f"{INITIATIVE} has no phase {INTEGRATE}"
RESOLVED = f"{INIT}\nmain\n"  # `clash.txt` with both sides kept and no marker left


def _clash(sandbox, repo) -> None:
    """`init/ship` and `main` each add `clash.txt` with other text, pushed: main no longer merges into the initiative."""
    sandbox.git(repo.path, "fetch", "--quiet", "origin")
    for branch in (INIT, "main"):
        sandbox.git(repo.path, "checkout", "--quiet", "-B", branch, f"origin/{branch}")
        (repo.path / "clash.txt").write_text(f"{branch}\n", encoding="utf-8")
        sandbox.git(repo.path, "add", "clash.txt")
        sandbox.git(repo.path, "commit", "--quiet", "-m", f"{branch}: clash.txt")
        sandbox.git(repo.path, "push", "--quiet", "origin", branch)


def _sent_back_by_the_lander(sandbox, repo) -> str:
    """The lander's send-back of the conflict, through the ports `cox lander once` builds: the integrate task it filed."""
    return sandbox.python_json(
        "import argparse, json; from pathlib import Path; from agent_tools import lander, lander_ports; "
        "from agent_tools.cli_route import _courier_profile; from harness import landing_ops as ops; "
        "profile = _courier_profile(argparse.Namespace(profile=None)); "
        "ports = lander_ports.build(Path(str(profile['workspace_dir'])).expanduser(), profile, log=lambda line: None); "
        f"repo = Path({str(repo.path)!r}); "
        f"record, why = ops.start_record(ports.conn, repo, initiative={INITIATIVE!r}, branch={INIT!r}, parent='main', "
        "parent_ref=lander.parent_ref_of(repo, 'main'), now=ports.now()); "
        "assert record is not None, why; "
        "moved = ops.take_parent_forward(ports.conn, repo, initiative=record['initiative'], "
        "parent_ref=lander.parent_ref_of(repo, 'main'), worker=ports.worker, now=ports.now(), fetch=lambda b: None); "
        "assert moved.status == 'conflict', moved; "
        "said = lander._send_back_initiative(ports, record, 'conflict', moved.detail, moved.paths); "
        "print(json.dumps(said[-1].rsplit(' ', 1)[-1]))")


def _resolution(sandbox, repo, task: str) -> dict[str, object]:
    """The scripted answers: the task's build also rewrites the conflicted `clash.txt` on origin's integrate branch to
    `RESOLVED`, and the phase reviewer approves."""
    marked = sandbox.git(repo.origin, "show", f"{INTEGRATE_BRANCH}:clash.txt") + "\n"  # `git` strips the last newline
    assert "<<<<<<<" in marked and ">>>>>>>" in marked, marked
    body = "".join(difflib.unified_diff(marked.splitlines(keepends=True), RESOLVED.splitlines(keepends=True),
                                        fromfile="a/clash.txt", tofile="b/clash.txt"))
    answers = _answers({task: 1})
    build = dict(answers[f"build@{task}"])
    build["patch"] = f"{build['patch']}diff --git a/clash.txt b/clash.txt\n{body}"
    build["files_touched"] = [*build["files_touched"], "clash.txt"]
    return {**answers, f"build@{task}": build}


def _chair_tick(sandbox) -> None:
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr


def _run_the_worker_once(sandbox, env, name) -> str:
    worker = Worker(sandbox, env, "once", "--name", name, "--lease-s", str(LEASE_S))
    try:
        worker.proc.wait(timeout=300)
    finally:
        worker.kill()
    return worker.said()


def _integrate_row(sandbox) -> list:
    [rows] = _owner(sandbox, "SELECT state, outcome, reason FROM phase_queue WHERE initiative = %s AND phase = %s",
                    args=(INITIATIVE, INTEGRATE))
    return rows[0]


def test_a_conflicted_initiatives_integrate_task_builds_on_the_integrate_branch(lane_machine):
    sandbox, repo, name, env, _, launchable = lane_machine
    _clash(sandbox, repo)
    task = _sent_back_by_the_lander(sandbox, repo)
    assert _record(sandbox, INITIATIVE)["state"] == "conflicted", _record(sandbox, INITIATIVE)
    launchable.scripted(_resolution(sandbox, repo, task))  # `build@<task>` resolving clash.txt, and the phase approval
    _chair_tick(sandbox)
    said = _run_the_worker_once(sandbox, env, name)
    row = _integrate_row(sandbox)
    assert f"claimed {INITIATIVE}/{INTEGRATE}" in said and NO_PHASE not in said, said
    assert row[:2] == ["finished", "approved"], (row, said)
    assert sandbox.git(repo.origin, "branch", "--list", INTEGRATE_BRANCH), said
    built = sandbox.git(repo.origin, "log", "--format=%(trailers:key=Cox-Task,valueonly,separator=)",
                        f"{INIT}..{INTEGRATE_BRANCH}")
    assert built.split() == [task], (built, row, said)
    assert sandbox.git(repo.origin, "show", f"{INTEGRATE_BRANCH}:clash.txt") == RESOLVED.strip(), said
