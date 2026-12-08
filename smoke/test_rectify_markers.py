"""A rectify build that leaves conflict markers is refused at once, naming file and line. Real Postgres, a local bare
origin, the real `cox worker` and `cox chair`; the scripted runner stands in for the model.

`init/ship` is a conflicted merge committed with its markers, as the lander leaves one, and the phase holds one task,
`p1-rectify`, which is a rectify task by its id. The configured check writes a sentinel file. Case one scripts a patch
that leaves the markers in `shared.txt`: the lane quarantines the task with `markers remain in shared.txt:<line>`,
stores it as a failed `checks` row, and the sentinel is never written, so no check ran. Case two scripts a patch that removes every marker: the checks run and
the task rolls up. Case three scripts a patch that deletes the `<<<<<<<` and `>>>>>>>` lines and keeps the `=======`
line: the lane quarantines it with `markers remain in shared.txt:<line>` for that line, and no check runs.
"""

from __future__ import annotations

import difflib
import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from smoke import plan
from smoke.conftest import TEAM
from smoke.test_phase_lane import (
    APPROVE,
    INIT,
    INITIATIVE,
    PASSWORD_ENV,
    PHASE,
    ROLE_ENV,
    THREADS,
    Worker,
    _owner,
    _row,
    _run_log,
    _until,
)

pytest.importorskip("psycopg")

TASK = f"{PHASE}-rectify"
BASE = "one\ntwo\nthree\n"
RESOLVED = "one\nTWO from p1\nTWO from p2\nthree\n"


def _patch(before: str, after: str) -> str:
    """A unified diff of `shared.txt` from `before` to `after`, as `git apply` takes it."""
    body = "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        fromfile="a/shared.txt", tofile="b/shared.txt"))
    return f"diff --git a/shared.txt b/shared.txt\n{body}"


def _answers(patch: str) -> dict[str, object]:
    build = {"patch": patch, "summary": "built", "files_touched": ["shared.txt"], "commands_run": []}
    return {"plan": {"steps": ["resolve the conflict"], "files_expected": [], "out_of_scope": []},
            f"build@{TASK}": build, "review_phase": APPROVE}


def _conflicted(sandbox, path: Path) -> str:
    """Merge two edits of one line in `path`, commit the conflict markers and all, push it as `init/ship`, and return
    the text of `shared.txt` as committed."""
    (path / "shared.txt").write_text(BASE, encoding="utf-8")
    sandbox.git(path, "add", "shared.txt")
    sandbox.git(path, "commit", "--quiet", "-m", "base")
    for side in ("p1", "p2"):
        sandbox.git(path, "checkout", "--quiet", "-b", f"side-{side}", "main")
        (path / "shared.txt").write_text(BASE.replace("two", f"TWO from {side}"), encoding="utf-8")
        sandbox.git(path, "commit", "--quiet", "-am", side)
    sandbox.git(path, "checkout", "--quiet", "side-p1")
    merged = subprocess.run(["git", "-C", str(path), "merge", "--no-edit", "side-p2"], env=sandbox.env,
                            capture_output=True, text=True)
    assert merged.returncode == 1, merged.stdout + merged.stderr
    sandbox.git(path, "add", "-A")
    sandbox.git(path, "commit", "--quiet", "-m", "merge with its markers")
    sandbox.git(path, "push", "--quiet", "origin", f"HEAD:refs/heads/{INIT}")
    return (path / "shared.txt").read_text(encoding="utf-8")


@pytest.fixture
def rectify_machine(launchable, repo) -> Iterator[tuple]:
    """The launchable sandbox as a phase-model machine whose one task is `p1-rectify`, on an `init/ship` that holds a
    committed conflict, with a sentinel check and a scoped store role for this test's worker. Yields (sandbox, repo,
    worker name, the worker's environment, the committed text, the sentinel path, the launchable)."""
    sandbox = launchable.sandbox
    marks = sandbox.home / "marks"
    marks.mkdir()
    sentinel = marks / "ran"
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["policy"] = {"dispatch": {"lane_model": "phase", "lane_prereqs": False}}
    cartridge["landing_areas"]["checks"] = [{"name": "sentinel", "cmd": f"touch {sentinel}"}]
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship a merge."))
    fields = {"id": TASK, "title": "Resolve the merge", "state": "ready", "phase": PHASE, "repo": "app"}
    sandbox.write(f"work/{INITIATIVE}/{PHASE}/{TASK}.md", plan.work_item_text(fields, "Resolve shared.txt."))
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr
    committed = _conflicted(sandbox, repo.path)
    launchable.scripted(_answers(_patch(committed, RESOLVED)))
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0 and "launch_epic" not in tick.stdout, tick.stdout + tick.stderr
    assert _row(sandbox)["state"] == "ready", tick.stdout

    name = f"smoke-{urlsplit(sandbox.store_url).path.rsplit('_', 1)[-1]}"
    login = "cox_w_" + name.replace("-", "_")
    _owner(sandbox, "INSERT INTO hosts (name, ssh, capacity, state, beat_at, versions_json, updated_at, updated_by, "
                    "threads) VALUES (%s, '', 1, 'up', '', '{}', '', 'smoke', %s)", args=(name, THREADS))
    try:
        made = sandbox.cox("setup", "store", "worker-role", name)
        assert made.returncode == 0, made.stdout + made.stderr
        lines = (sandbox.home / ".config" / "agent-tools" / "garage.env").read_text(encoding="utf-8").splitlines()
        values = dict(line.split("=", 1) for line in lines if "=" in line)
        env = {**sandbox.env, ROLE_ENV: values[ROLE_ENV], PASSWORD_ENV: values[PASSWORD_ENV]}
        yield sandbox, repo, name, env, committed, sentinel, launchable
    finally:
        _owner(sandbox, f"DO $$BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{login}') "
                        f"THEN EXECUTE 'DROP OWNED BY {login}'; EXECUTE 'DROP ROLE {login}'; END IF; END$$")


def test_a_rectify_build_that_leaves_the_markers_is_quarantined_naming_the_line_and_no_check_runs(rectify_machine):
    sandbox, repo, name, env, committed, sentinel, launchable = rectify_machine
    line = next(i for i, text in enumerate(committed.splitlines(), 1) if text.startswith("<<<<<<<"))
    launchable.scripted(_answers(_patch(committed, committed.replace("three", "three, kept"))))
    worker = Worker(sandbox, env, "once", "--name", name)
    try:
        reason = f"markers remain in shared.txt:{line}"
        _until(lambda: f"lane: {TASK} failed: {reason}" in _run_log(sandbox, _row(sandbox)["run_id"]), 240,
               "the refusal in the run log")
    finally:
        worker.kill()
    assert not sentinel.exists()  # the configured check never ran
    assert f"lane: {TASK} rolled up" not in _run_log(sandbox, _row(sandbox)["run_id"])
    # The reason is stored as a failed `checks` row, which is what the task's next build is shown (`lane_feedback`).
    stored = _owner(sandbox, "SELECT result_json::text FROM step_results WHERE initiative = %s AND phase = %s "
                             "AND task_id = %s AND kind = 'checks'", args=(INITIATIVE, PHASE, TASK))[0]
    assert any(reason in row[0] for row in stored), stored


def test_a_rectify_build_that_leaves_only_the_separator_is_quarantined_naming_its_line_and_no_check_runs(
        rectify_machine):
    sandbox, repo, name, env, committed, sentinel, launchable = rectify_machine
    kept = [text for text in committed.splitlines(keepends=True) if not text.startswith(("<<<<<<<", ">>>>>>>"))]
    # The refusal names the line in the tree the build left, which is one above the committed line: `<<<<<<<` is gone.
    line = next(i for i, text in enumerate(kept, 1) if text == "=======\n")
    launchable.scripted(_answers(_patch(committed, "".join(kept))))
    worker = Worker(sandbox, env, "once", "--name", name)
    try:
        reason = f"markers remain in shared.txt:{line}"
        _until(lambda: f"lane: {TASK} failed: {reason}" in _run_log(sandbox, _row(sandbox)["run_id"]), 240,
               "the refusal in the run log")
    finally:
        worker.kill()
    assert not sentinel.exists()  # the configured check never ran
    assert f"lane: {TASK} rolled up" not in _run_log(sandbox, _row(sandbox)["run_id"])
    stored = _owner(sandbox, "SELECT result_json::text FROM step_results WHERE initiative = %s AND phase = %s "
                             "AND task_id = %s AND kind = 'checks'", args=(INITIATIVE, PHASE, TASK))[0]
    assert any(reason in row[0] for row in stored), stored


def test_a_rectify_build_that_removes_every_marker_runs_its_checks_and_rolls_up(rectify_machine):
    sandbox, repo, name, env, committed, sentinel, launchable = rectify_machine
    worker = Worker(sandbox, env, "once", "--name", name)
    try:
        _until(lambda: f"lane: {TASK} rolled up" in _run_log(sandbox, _row(sandbox)["run_id"]), 240, "the roll-up")
    finally:
        worker.kill()
    assert sentinel.exists()  # the configured check ran
    assert "markers remain" not in _run_log(sandbox, _row(sandbox)["run_id"])
